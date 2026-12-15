#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dsp平台 × note平台 合并榜单图（豆瓣发帖用）。

2026-11-05 定：出图之后把两个平台的 24 小时增量合成图，存dsp平台仓库根目录，
豆瓣发帖改用合成图（douban.py 的 CHARTS）。**和原来一样每个分类一张图**
（文件名 combined_<分类>.png，图上不写分类名，与原分类榜同款标题
「24 小时增量」），每张**只列前 20 名**。文件名刻意避开 chart_*.png：
render_charts 每轮会清同前缀旧图。

列头（2026-11-05 用户定，不带平台前缀，平台靠措辞区分——dsp平台叫播放量/参与、
note平台叫浏览量/讨论）：总播放量/参与 · 24小时播放量/参与 · 总浏览量/讨论 ·
24小时浏览量/讨论。note平台那一半 2026-11-08 起按 note_metric 动态二选一：
窗口内 App 讨论数覆盖够（≥阈值）就写「讨论」、数值也用讨论数；覆盖不足
才退回「笔记」（网页快照第三列），列头跟着多数行走，绝不拿笔记冒充讨论。

2026-11-11 定版版式（用户确认，不再回退）：24h 播放/浏览增量后面同一行加 `（+3%）` 环比（3 位数
如 +216% 自动把百分比列撑宽）；主数字、参与人数去 `+`，负数保留 `−`；
F 固定列，列名和数据块都按列居中，主题列后固定 44px 接数据列；画布按内容
自适应宽度；红 rgb(247,63,67) / 绿 rgb(4,195,81)（微信指数同款，2026-11-12 改了）。

排序：图内按**dsp平台 24 小时播放量降序**（2026-11-05 用户定）。
dsp平台算不出的按总播放量排后面，只在note平台有的排最后（按note平台 24 小时浏览量）。
**两个平台的 24 小时增量都算不出的主题不上图**（与分类榜同一规矩，用户定）；
同名主题（dsp平台允许两个 ch_id 同名，如「黄景瑜」）**以数量高的为准**（不合计）
—— 取总播放量高的那条，整行数值都来自它。

数据**全部离线**：dsp平台读本仓库 history.json.gz，note平台读本仓库
xhs_history.json.gz（2026-11-05 合并自 xhs-tag-monitor），增量走各自
monitor 的同一套函数 —— 合成图上的数和控制台、分类榜单图上是同一个数。
note平台模块缺失时返回空列表跳过，不影响采集主流程。

用法：
    python combine_charts.py                # 生成全部分类的 combined_<分类>.png（不管几点）
    python combine_charts.py --auto         # 按计划出图：北京时间 0 点那轮才画（workflow 用）
    python combine_charts.py --only 女明星   # 只出某一个分类
"""
import importlib.util
import os
import sys
import time

import common
import monitor as dy            # dsp平台侧：fmt / fmt_period / fmt_people / aligned_day_pair
from chart_fonts import pick_font_factory, draw_num, num_advance, spaced, INK, GREY, MID, HAIR

HERE = os.path.dirname(os.path.abspath(__file__))

# 存成调色板 PNG 的色数。**32 会把环比的红绿洗淡**（2026-11-12 实测：32 色时
# 红 (247,63,67)→(248,85,88)、绿 (4,195,81)→(77,206,129)，绿色几乎变成薄荷绿，
# 图上看就是「环比颜色太淡」）。64 色两色都能还原到 ±3 以内，只多 9KB。
PALETTE_COLORS = 64

# 环比涨跌色：照微信指数那两颗（2026-11-12 用户指定）。原来是 (72,0,4)/(0,36,18)，
# 深到发黑，图上看就是「颜色太淡」。
QOQ_UP_COLOR = (247, 63, 67)     # #F73F43
QOQ_DOWN_COLOR = (4, 195, 81)    # #04C351

xhs_mon = None                  # note_monitor 模块，merged_rows() 时加载
note_metric = None               # 讨论数/笔记数的展示口径选择


def _out_name(cat, tag=None):
    import re
    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", (cat or "").strip()) or "未分类"
    if tag:                      # 补历史 / 自定义窗口：带上标记，别覆盖默认那张
        safe = "%s_%s" % (safe, tag)
    return "combined_%s.png" % safe


def _hours_label(hours):
    n = int(round(hours)) if abs(hours - round(hours)) < 1e-6 else round(hours, 1)
    return "%s 小时" % n


def make_window(hours=24.0, end_ts=None, tol_h=None, label=None, tag=None,
                title=None):
    """窗口描述（行计算、版式文字、文件名都读这一份）。

    2026-11-29 用户要「灵活自定义时间」后加的：分类图不再写死 24 小时，
    近 N 小时 / 自选起止都归到「终点 + 长度」这一种表达，图上的标题、
    列名、页脚排序说明一起跟着变。
    title 只覆盖大标题（自选起止时用户要「11.23-11.29增长」这种日期写法，
    列名/页脚仍按窗口长度走）；不给就沿用「<长度>增长」。
    """
    hours = float(hours)
    label = label or _hours_label(hours)
    # 列名/页脚的单位词：整周窗口（156–180 小时 = 6.5–7.5 天，容下 168h 整周
    # 和预览时差几小时的 166.9h）写「周」——周播放量/参与、周浏览量/讨论、
    # 按dsp平台周播放量排序（用户 2026-11-30 定）；其余长度沿用「<小时数>」。
    short = "周" if 156.0 <= hours <= 180.0 else label.replace(" ", "")
    return {"hours": hours, "end_ts": end_ts, "tol_h": tol_h,
            "label": label, "short": short, "tag": tag,
            "title": title}


WIN_DEFAULT = make_window(24.0)


def _win_qoq(mod, snaps, win, base_ts, d1, span):
    """环比：24 小时沿用「昨天同口径」，其它长度取紧邻的上一个等长窗口。"""
    if d1 is None or base_ts is None:
        return None
    if abs(win["hours"] - 24.0) < 1e-6:
        d1p, spanp = mod.prev_day_delta(snaps, base_ts)
        qoq, _ = mod.qoq_of(d1, span, d1p, spanp)
        return qoq
    lo, hi = span * 0.6, span * 1.4
    d1p, spanp = mod.prev_window_delta(snaps, base_ts, span * 3600, lo, hi,
                                       strict=False)
    qoq, _ = mod.qoq_of(d1, span, d1p, spanp, span_lo=lo, span_hi=hi,
                        min_prev=max(2000, int(10000 * min(1.0, win["hours"] / 24.0))))
    return qoq


def _day_end_ts(at):
    """'YYYY-MM-DD' → 该日 24 小时窗口的终点（次日 00:00 北京时间）。

    今天与未来没有次日数据，返回 None，落回「最新快照」的老口径。
    """
    if not at:
        return None
    from datetime import datetime, timedelta, timezone
    try:
        day = datetime.strptime(str(at).strip(), "%Y-%m-%d")
    except ValueError:
        raise ValueError("日期格式应为 YYYY-MM-DD")
    end = (day + timedelta(days=1)).replace(tzinfo=timezone(timedelta(hours=8)))
    ts = end.timestamp()
    return None if ts > time.time() else ts


def _load_xhs():
    """加载note平台抓取模块（2026-11-05 合并后与本脚本同仓库）"""
    path = os.path.join(HERE, "note_monitor.py")
    if not os.path.isfile(path):
        return None
    spec = importlib.util.spec_from_file_location("note_monitor", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["note_monitor"] = mod
    spec.loader.exec_module(mod)
    return mod


# 三个出图模块原来各有一份相同的 _load_json；实现收到 common.load_json。
_load_json = common.load_json


def dy_rows_by_name(win=None):
    """dsp平台侧离线算行：同名主题以数量高的为准（不合计）。返回 {名字: row}

    win 是 make_window() 的窗口描述；不给就是默认的「最新 24 小时」。
    """
    win = win or WIN_DEFAULT
    topics = [t for t in (_load_json(dy.TOPICS_FILE) or []) if t.get("ch_id")]
    hist = dy.load_history()
    agg = {}
    for t in topics:
        ch = str(t["ch_id"])
        snaps = sorted(hist.get(ch) or [], key=lambda s: s[0])
        if not snaps:
            continue
        latest = snaps[-1]
        val = latest[1]
        users = latest[2] if len(latest) > 2 else None
        # 出图口径：终点（最新或锚定时刻）与「终点 − 窗口长度」的一对快照
        pair = dy.aligned_window_pair(snaps, win["hours"], end_ts=win["end_ts"],
                                      tol_h=win["tol_h"])
        if pair:
            b, e = pair
            d1, span, base_ts = e[1] - b[1], (e[0] - b[0]) / 3600.0, b[0]
            end_ts = e[0]
            du1 = (e[2] - b[2]) if (len(e) > 2 and len(b) > 2
                                    and e[2] is not None and b[2] is not None) else None
        else:
            d1, span, base_ts, du1, end_ts = None, None, None, None, None
        # 环比：24 小时是「昨天同口径」，其它长度是紧邻的上一个等长窗口；
        # 算不出就是 None，图上不写百分比。
        qoq = _win_qoq(dy, snaps, win, base_ts, d1, span)
        name = str(t.get("name") or ch).strip()
        row = agg.get(name)
        if row is None:
            agg[name] = {"name": name, "cat": str(t.get("category") or "").strip(),
                         "cats": list(t.get("categories") or [str(t.get("category") or "未分类")]),
                         "val": val, "users": users, "d1": d1,
                         "du1": du1, "span": span, "base_ts": base_ts, "end_ts": end_ts,
                         "qoq": qoq}
            continue
        # 同名主题：以总播放量高的那条为准，整行数值都来自它，不做合计
        if (val or 0) > (row["val"] or 0):
            agg[name] = {"name": name, "cat": str(t.get("category") or "").strip(),
                         "cats": list(t.get("categories") or [str(t.get("category") or "未分类")]),
                         "val": val, "users": users, "d1": d1,
                         "du1": du1, "span": span, "base_ts": base_ts, "end_ts": end_ts,
                         "qoq": qoq}
    return agg


def xhs_rows_by_name(win=None):
    """note平台侧离线算行。隔壁仓库不在时返回 None（调用方据此跳过合成）

    出图口径与dsp平台一致（同一个窗口描述），按对齐快照重算 d1/du1。
    """
    win = win or WIN_DEFAULT
    global note_metric
    if xhs_mon is None:
        return None
    if note_metric is None:
        try:
            import note_metric as _m
            note_metric = _m
        except Exception:                            # noqa: BLE001
            note_metric = False                       # 标记「试过但没有」，别反复重试
    series = note_metric.app_series() if note_metric else {}
    topics = _load_json(os.path.join(HERE, "xhs_topics.json")) or []
    hist = xhs_mon.load_history()
    pid_of = {str(t.get("name") or "").strip(): str(t.get("page_id") or "")
              for t in topics}
    out = {}
    for r in xhs_mon.rows_from_history(topics, hist):
        nm = str(r["name"]).strip()
        snaps = sorted(hist.get(pid_of.get(nm, "")) or [], key=lambda x: x[0])
        pair = (xhs_mon.aligned_window_pair(snaps, win["hours"], end_ts=win["end_ts"],
                                            tol_h=win["tol_h"]) if snaps else None)
        if pair:
            b, e = pair
            r["d1"] = e[1] - b[1]
            r["span"] = (e[0] - b[0]) / 3600.0
            r["base_ts"] = b[0]
            r["end_ts"] = e[0]
            r["du1"] = (e[2] - b[2]) if (len(e) > 2 and len(b) > 2
                                        and e[2] is not None and b[2] is not None) else None
        else:
            r["d1"] = r["span"] = r["base_ts"] = r["du1"] = r["end_ts"] = None
        # 环比：图表自己的对齐窗口 vs 上一个等长窗口；算不出就 None（图上不写）
        r["qoq"] = _win_qoq(xhs_mon, snaps, win, r["base_ts"], r["d1"], r["span"])
        # 讨论数覆盖 ≥23h 就用讨论数，否则退回笔记数（H5 数据不参与，见 note_metric）。
        # 2026-11-29：pick 带上图表窗口——周图的讨论增量要跟周窗口走，
        # 不能拿 24 小时的增量冒充（用户发现「32万」其实是 24h 的数）。
        if note_metric:
            m = note_metric.pick(pid_of.get(nm, ""), r.get("discusses"), r.get("du1"), series,
                                hours=win["hours"], end_ts=win["end_ts"], tol_h=win["tol_h"])
            r["m_name"], r["m_val"], r["m_delta"] = m["metric"], m["value"], m["delta"]
        else:
            r["m_name"], r["m_val"], r["m_delta"] = "笔记", r.get("discusses"), r.get("du1")
        out[nm] = r
    return out


def _row_key(r):
    """图内排序：dsp平台 24h 降序 → dsp平台算不出的按总播放量 → 仅note平台的按 xhs 24h"""
    d, x = r["dy"], r["xhs"]
    if d is not None:
        if d["d1"] is not None:
            return (0, -d["d1"], -(d["val"] or 0))
        return (1, 0, -(d["val"] or 0))
    xd = (x or {}).get("d1")
    return (2, -(xd or 0), 0)


def merged_rows(win=None):
    """全部行（不分组）。返回 (rows, 是否有note平台数据)"""
    global xhs_mon
    if xhs_mon is None:
        xhs_mon = _load_xhs()
    dy_map = dy_rows_by_name(win=win)
    xhs_map = xhs_rows_by_name(win=win)
    if xhs_map is None:
        return None, False
    names = list(dy_map.keys()) + [n for n in xhs_map if n not in dy_map]
    out = []
    for n in names:
        d, x = dy_map.get(n), xhs_map.get(n)
        if d is None and x is None:
            continue
        # 与分类榜同一规矩：24 小时增量算不出的不上图（用户 2026-11-05 定）。
        # 两个平台都算不出（刚入库、断档）才整行撤下；一边够格就照常上榜，
        # 不够的那边照旧显示「—」。
        d_ok = bool(d and d["d1"] is not None)
        x_ok = bool(x and x["d1"] is not None)
        if not (d_ok or x_ok):
            continue
        out.append({"name": n, "dy": d, "xhs": x})
    out.sort(key=_row_key)
    return out, True


def merged_sections(win=None):
    """按分类分组：[(分类, rows)]，分类按该类最高dsp平台窗口增量降序（与分类榜一致）"""
    rows, has_xhs = merged_rows(win=win)
    if not has_xhs:
        return None, False
    groups = {}
    for r in rows:
        src = r["dy"] or r["xhs"] or {}
        cats = list(src.get("cats") or [src.get("cat") or "未分类"])
        for cat in cats:                 # 一个主题出现在它所属的每个分类图里
            groups.setdefault(cat, []).append(r)

    def cat_key(cat):
        tops = [x["dy"]["d1"] for x in groups[cat]
                if x["dy"] and x["dy"]["d1"] is not None]
        return (0 if tops else 1, -max(tops or [0]))

    order = sorted(groups, key=cat_key)
    return [(cat, groups[cat]) for cat in order], True


# ---------------------------------------------------------------- 画图

def _delta_num(v):
    """讨论数增量统一用「万」（用户 2026-11-07 定：增量就用万位单位）。

    不用「亿」—— 增量是每天要看的变化量，万位粒度更细，
    「+1,284万」比「+1.28亿」更容易和别的主题横向比。
    """
    if v is None:
        return "—"
    return ("+" if v >= 0 else "-") + xhs_mon.fmt_wan(abs(v))


def _cells(r):
    """一行的四段文字：(dsp平台总量, douyin24h, note平台总量, xhs24h)

    总量列放**累计绝对值**（参与人数=最新快照的 users，不带 + 号），
    24 小时列放**增量**（du1）—— 两列不能混，混了就会出现
    「总参与人数和 24 小时一模一样」这种怪事（2026-11-05 踩过）。
    """
    d_, x = r["dy"], r["xhs"]
    if d_ and d_["val"] is not None:
        a1 = dy.fmt(d_["val"]) + " / " + (dy.fmt_wan(d_["users"]) if d_["users"] else "—")
        b1 = (dy.fmt_period(d_["d1"]) if d_["d1"] is not None else "—") \
             + " / " + dy.fmt_people(d_["du1"])
    else:
        a1 = b1 = "—"

    a2 = b2 = "—"
    if x and x.get("views") is not None:
        # 第二段按 note_metric 的口径：讨论数与增量统一用「万」（2026-11-08 用户定，
        # 与增量列同单位好横向比），笔记数沿用原来的「万」
        if (x.get("m_name") or "笔记") == "讨论":
            mv = xhs_mon.fmt_wan(x["m_val"]) if x.get("m_val") else "—"
            md = _delta_num(x.get("m_delta"))
        else:
            mv = xhs_mon.fmt_wan(x["discusses"]) if x.get("discusses") else "—"
            md = xhs_mon.fmt_people(x.get("du1"))
        a2 = xhs_mon.fmt_yi(x["views"]) + " / " + mv
        if x.get("d1") is not None:
            b2 = xhs_mon.fmt_period(x["d1"]) + " / " + md
    return a1, b1, a2, b2


def _qtext(q):
    """环比百分比：正数 +8%，负数 −24%；没有值返回空串。"""
    if q is None:
        return ""
    return ("−" + str(abs(int(round(q)))) + "%") if q < 0 else ("+" + str(int(round(q))) + "%")


def _no_plus(s):
    """主数字、参与人数、笔记数去 + 号；负号保留。"""
    return s.replace("+", "") if isinstance(s, str) else s


def _split_cell(cell, q):
    """拆 24h 单元格为 (主数字, 环比, 尾段)。

    cell 形如 '+30,902万 / +1.3万'，返回 ('30,902万', '(+3%)', ' / 1.3万')；
    没有环比时 pct 为空串；"—" 原样返回。
    """
    if cell == "—":
        return "—", "", ""
    head, sep, tail = cell.partition(" / ")
    sub = (sep + tail) if sep else ""
    pct = ("(" + _qtext(q) + ")") if q is not None else ""
    return _no_plus(head), pct, _no_plus(sub)


def _render(cat, rows, out_dir, fonts, tag=None, win=None):
    """一个分类一张图，返回输出路径。

    2026-11-11 最终版式（用户定）：
      · 24h 列 = 主数字 +（环比）+ / 参与人数，三列固定，主数字/参与去 +，环比带 +
      · 列名、数据块都按列居中；主题列后固定 44px 接数据列
      · 画布宽度按内容自适应；三位数百分比会把百分比列撑宽，不截断

    2026-11-29：窗口不再写死 24 小时，标题/列名/页脚排序说明跟着 win 走
    （默认仍是 24 小时，输出与之前逐字节一致）。
    """
    from PIL import Image, ImageDraw
    F = fonts
    win = win or WIN_DEFAULT
    span_label, span_short = win["label"], win["short"]

    M, PAD, GAP, NAME_GAP = 88, 14, 40, 44
    ROWH, TOP = 86, 384
    FAINT = (216, 216, 222)
    QOQ_UP = QOQ_UP_COLOR
    QOQ_DOWN = QOQ_DOWN_COLOR
    f_c1 = F(24)
    f_c2 = F(27, True)
    f_c3 = F(24)
    f_c4 = F(27, True)
    f_q = F(19, True)            # 环比要「跳出来」：加了粗（2026-11-12，18px 常规太弱）
    f_name = F(28)

    cells = [(r["name"],) + _cells(r) for r in rows]
    parts = []
    for t, r in zip(cells, rows):
        p1 = _split_cell(t[2], (r.get("dy") or {}).get("qoq"))
        p2 = _split_cell(t[4], (r.get("xhs") or {}).get("qoq"))
        parts.append((t[0], _no_plus(t[1]), p1, _no_plus(t[3]), p2))

    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    n_disc = sum(1 for r in rows if (r.get("xhs") or {}).get("m_name") == "讨论")
    tail = "讨论" if n_disc * 2 > max(len(rows), 1) else "笔记"
    h1 = "总播放量/参与"
    h2 = "%s播放量/参与" % span_short
    h3 = "总浏览量/" + tail
    h4 = "%s浏览量/%s" % (span_short, tail)

    w1 = max([num_advance(p[1], f_c1) for p in parts]
             + [probe.textlength(h1, font=F(19))])
    w3 = max([num_advance(p[3], f_c3) for p in parts]
             + [probe.textlength(h3, font=F(19))])

    def grid(side, header):
        mains = [p[side][0] for p in parts]
        pcts = [p[side][1] for p in parts]
        subs = [p[side][2] for p in parts]
        mm = max([num_advance(x, f_c2) for x in mains] + [0])
        mp = max([probe.textlength(x, font=f_q) for x in pcts] + [0])
        ms = max([num_advance(x, f_c2) for x in subs] + [0])
        dataw = mm + 8 + mp + 10 + ms
        return max(dataw, probe.textlength(header, font=F(19))), mm, mp, ms, dataw

    w2, w2m, w2p, w2s, d2w = grid(2, h2)
    w4, w4m, w4p, w4s, d4w = grid(4, h4)
    name_w = max([probe.textlength(p[0], font=f_name) for p in parts] + [0]) + 8

    c1l = M + name_w + NAME_GAP
    c1r = c1l + w1
    c2l = c1r + GAP
    c2r = c2l + w2
    c3l = c2r + GAP
    c3r = c3l + w3
    c4l = c3r + GAP
    c4r = c4l + w4
    W = int(c4r + PAD + M)
    RIGHT = W - M

    H = TOP + len(rows) * ROWH + 150
    img = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(img)

    # 顶部：kicker + 数据实际跨度 + 大标题
    kw = spaced(d, M, 128, "DOUYIN × XIAOHONGSHU · GROWTH", F(19), GREY, spacing=3)
    _items = [r["dy"] for r in rows
              if r["dy"] and r["dy"].get("d1") is not None
              and r["dy"].get("base_ts") and r["dy"].get("end_ts")]
    if _items:
        _b = min(x["base_ts"] for x in _items)
        _e = max(x["end_ts"] for x in _items)
        tm = "%s - %s" % (dy.ts_label(_b), dy.ts_label(_e))
    else:
        tm = "暂无 %s数据" % span_label
    avail = RIGHT - (M + kw) - 26
    fs = 24
    while fs > 18 and d.textlength(tm, font=F(fs, True)) > avail:
        fs -= 1
    d.text((RIGHT, 128), tm, font=F(fs, True), fill=(52, 52, 60), anchor="rm")
    # 大标题：自选起止用日期区间（11.23-11.29增长），其余跟窗口长度走；
    # 窗口特别长时缩字号，别顶到右边
    title = win.get("title") or "%s增长" % span_label
    t_fs = 64
    while t_fs > 40 and d.textlength(title, font=F(t_fs, True)) > RIGHT - M:
        t_fs -= 2
    d.text((M, 232), title, font=F(t_fs, True), fill=INK, anchor="lm")
    d.line([M, 312, RIGHT, 312], fill=INK, width=3)

    # 平台组标签居中在两列上方
    f_grp = F(27, True)
    d.text(((c1l + c2r) / 2, 292), "dsp平台", font=f_grp, fill=(52, 52, 60), anchor="mm")
    d.text(((c3l + c4r) / 2, 292), "note平台", font=f_grp, fill=(52, 52, 60), anchor="mm")

    # 列名居中，和数据块同一条中心线
    for center, txt, fnt, fill in [
        ((c1l + c1r) / 2, h1, F(19), GREY),
        ((c2l + c2r) / 2, h2, F(19, True), INK),
        ((c3l + c3r) / 2, h3, F(19), GREY),
        ((c4l + c4r) / 2, h4, F(19, True), INK),
    ]:
        d.text((center, 362), txt, font=fnt, fill=fill, anchor="mm")

    def draw_24h(left, max_main, max_pct, p, q, y):
        main, pct, sub = p
        draw_num(d, (left, y), main, f_c2,
                 FAINT if main == "—" else INK, anchor="lm")
        pct_x = left + max_main + 8
        sub_x = pct_x + max_pct + 10
        if pct:
            d.text((pct_x, y + 2), pct, font=f_q,
                   fill=QOQ_UP if (q or 0) >= 0 else QOQ_DOWN, anchor="lm")
        if sub:
            draw_num(d, (sub_x, y), sub, f_c2, INK, anchor="lm")

    for j, p in enumerate(parts):
        nm, a1, p1, a2, p2 = p
        y = j * ROWH + TOP + 42
        d.text((M, y), nm, font=f_name, fill=INK, anchor="lm")
        draw_num(d, ((c1l + c1r) / 2, y), a1, f_c1,
                 FAINT if a1 == "—" else MID, anchor="mm")
        draw_num(d, ((c3l + c3r) / 2, y), a2, f_c3,
                 FAINT if a2 == "—" else MID, anchor="mm")
        draw_24h(c2l + (w2 - d2w) / 2, w2m, w2p, p1,
                 (rows[j].get("dy") or {}).get("qoq"), y)
        draw_24h(c4l + (w4 - d4w) / 2, w4m, w4p, p2,
                 (rows[j].get("xhs") or {}).get("qoq"), y)
        if j < len(parts) - 1:
            yy = (j + 1) * ROWH + TOP
            d.line([M, yy - 1, RIGHT, yy - 1], fill=HAIR, width=1)

    fy = TOP + len(rows) * ROWH + 56
    d.line([M, fy, RIGHT, fy], fill=INK, width=2)
    src = "数据来源：dsp平台主题页 / note平台主题"
    d.text((M, fy + 34), src, font=F(20), fill=GREY, anchor="lm")
    d.text((M + d.textlength(src, font=F(20)) + 18, fy + 34),
           "· 按dsp平台%s播放量排序" % span_short, font=F(20), fill=GREY, anchor="lm")
    spaced(d, RIGHT, fy + 34, "observatrice", F(19), (182, 182, 192),
           spacing=3, right=True)

    path = os.path.join(out_dir, _out_name(cat, tag))
    img.convert("P", palette=Image.ADAPTIVE, colors=PALETTE_COLORS).save(path, optimize=True)
    return path


def _pick_font_factory():
    """保留旧名字，实现和分类榜共用 chart_fonts 那一份候选"""
    return pick_font_factory()


def _window_from_args(at=None, hours=None, start=None, end=None):
    """把出图工作台的三种时间选择收成一份窗口描述 + 文件名后缀。"""
    from datetime import datetime, timedelta, timezone
    CST = timezone(timedelta(hours=8))

    def _ts(text, label):
        text = str(text).strip().replace("T", " ")
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.strptime(text, fmt).replace(tzinfo=CST).timestamp()
            except ValueError:
                continue
        raise ValueError("%s格式应为 YYYY-MM-DD HH:MM" % label)

    if start and end:
        s_ts, e_ts = _ts(start, "开始时间"), _ts(end, "结束时间")
        if e_ts <= s_ts:
            raise ValueError("结束时间要晚于开始时间")
        hours = (e_ts - s_ts) / 3600.0
        tag = "%s-%s" % (datetime.fromtimestamp(s_ts, CST).strftime("%m%d%H"),
                         datetime.fromtimestamp(e_ts, CST).strftime("%m%d%H"))
        # 大标题统一写「日期区间 增长」：11.23-11.29 增长（用户 2026-11-30 定）。
        # 终点若是 00:00（如「这周一 0 点」），那天不算在内，
        # 取终点前一秒所在日期，整周窗口才写成 11.23-11.29 而不是 -11.30。
        # 「周」只体现在列名/页脚（见 make_window），不再进标题。
        _s_dt = datetime.fromtimestamp(s_ts, CST)
        _e_dt = datetime.fromtimestamp(e_ts, CST) - timedelta(seconds=1)
        title = "%s-%s 增长" % (_s_dt.strftime("%m.%d"), _e_dt.strftime("%m.%d"))
        return make_window(hours, end_ts=e_ts, tag=tag, title=title)

    if hours:
        hours = float(hours)
        return make_window(hours, tag=("%gh" % hours).replace(".0h", "h"))

    end_ts = _day_end_ts(at)
    # 今天及以后没有「次日 00:00」的数据，end_ts 为 None 时等同于最新口径，
    # 这时也别在文件名里加日期，免得和自动出图那张分家。
    tag = None if end_ts is None else str(at).strip()
    return make_window(24.0, end_ts=end_ts, tag=tag)


def build(out_dir=None, only=None, names=None, at=None, hours=None,
          start=None, end=None):
    """生成合成图。两种模式：
    常规：每个分类一张，返回路径列表；note平台数据不可用时返回 []
    names=[主题名]（监控台自选）：只画勾选的主题，**合成一张扁平榜**
      combined_自选.png（发帖用 --charts 直接指它）；一个都匹配不上返回 []

    时间口径（出图工作台用，都可以不填）：
      · 什么都不给 = 「最新滚动 24 小时」，每天 0 点自动出图走的也是这条；
      · at='YYYY-MM-DD' = 补历史那一天（窗口锚到次日 00:00），文件名带日期；
      · hours=N = 近 N 小时（终点是最新快照），文件名带 Nh；
      · start/end='YYYY-MM-DD HH:MM' = 自选起止，文件名带 起-止。
    非默认窗口会另存文件，不覆盖当天那张 combined_<分类>.png。
    """
    win = _window_from_args(at=at, hours=hours, start=start, end=end)
    if names:
        want = {str(n).strip() for n in names if str(n).strip()}
        rows, has_xhs = merged_rows(win=win)
        if not has_xhs:
            print("合成图跳过：note平台模块不可用（note_monitor.py）")
            return []
        rows = [r for r in rows if r["name"] in want]
        if not rows:
            print("自选合成图跳过：勾选的主题都没有数据")
            return []
        out_dir = out_dir or HERE
        F = _pick_font_factory()
        return [_render("自选", rows[:20], out_dir, F, tag=win["tag"], win=win)]

    sections, has_xhs = merged_sections(win=win)
    if not has_xhs:
        print("合成图跳过：note平台模块不可用（note_monitor.py）")
        return []
    if only:
        sections = [(c, rs) for c, rs in sections if c == only]
    out_dir = out_dir or HERE
    if not sections:
        print("合成图跳过：没有可用的快照")
        return []

    # 字体候选与「自选榜」共用同一份工厂，不要在这里再写一套列表：
    # 2026-11-06 就因为这处仍是旧的「Windows 路径优先」列表、没带随仓库分发的字体，
    # 云端（已取消 apt 装中文字体）找不到任何中文，每轮都提交一批豆腐块合成图。
    F = _pick_font_factory()

    paths = []
    for cat, rs in sections:
        # 只列前 20 名（用户定）
        paths.append(_render(cat, rs[:20], out_dir, F, tag=win["tag"], win=win))
    return paths


def bj_hour():
    """当前北京时间的小时（0-23）。云端 runner 是 UTC，别直接用 tm_hour。"""
    return (time.gmtime().tm_hour + 8) % 24


def due_now():
    """现在该不该出图。

    2026-11-07 用户定：只在北京时间 0 点那一轮出图——一天一张，和豆瓣发帖同频；
    其余 23 轮只更新数据不画图。CHARTS=1 可在任何时间强制出图（手动补图 / 调试）。
    这段判断 2026-11-09 从 monitor.py 搬过来：douyin/xhs改成并行采集后，
    monitor.py 跑完时note平台数据可能还没落盘，出图必须由 workflow 单独一步、
    两个采集都结束之后再调（见 monitor.yml）。
    """
    return os.environ.get("CHARTS", "").strip() == "1" or bj_hour() == 0


def main():
    import argparse
    ap = argparse.ArgumentParser(description="dsp平台 × note平台 合并榜单图")
    ap.add_argument("--only", metavar="分类", help="只出某一个分类（如 女明星）")
    ap.add_argument("--auto", action="store_true",
                    help="按计划判断（北京时间 0 点或 CHARTS=1），不该出图就跳过")
    args = ap.parse_args()
    if args.auto and not due_now():
        print("合成图跳过：北京时间 %d 点轮次不出图（只在 0 点轮次出，CHARTS=1 可强制）"
              % bj_hour())
        return
    paths = build(only=args.only)
    for p in paths:
        print("已生成 %s（%.1f KB）" % (p, os.path.getsize(p) / 1024))
    if not paths:
        print("没有生成任何图")


if __name__ == "__main__":
    main()
