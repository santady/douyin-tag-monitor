#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单主题 · 每小时增长图（dsp平台 × note平台）。

用户 2026-11-08 要的：「图片内容为 今天是太阳雨 每个小时的dsp平台和note平台各数据增长量」。
合并榜单图（combine_charts.py）是「24 小时一列」的横截面，这张是**同一主题按小时排开**
的纵切面：每小时dsp平台播放量/参与人数、note平台浏览量/讨论数各涨了多少。

口径：
  · 只认整点档：相邻两条快照跨度在 0.9–1.5 小时之间才算一个「小时」。
    云端漏采（如 18:01、23:01 断档）那一段**直接不列**，不把 2 小时的量摊成 1 小时，
    也不合并到相邻小时 —— 数字照实，缺就缺。
  · 两个平台取**同一个小时集合**（交集），这样每一行都是同一小时的对比；
    一边有、另一边没有的档，两个平台一起不列。
  · dsp平台：播放量、参与人数（榜单口径）。note平台：浏览量、讨论数
    （讨论数只认 App 网关的精确值，见 note_metric._is_app；没跑那一轮就留空）。
  · 增量 = 本档 − 上一档，与 App/控制台的「较上次」完全同源。

版式（用户 2026-11-08 定）：**整体照抄合并榜单图**（combine_charts 的 _render），
kicker / 64px 大标题 / 3px 主横线 / 灰黑两级列头 / 发丝线 / 「数据来源」+ observatrice
字标全都一样；**多余的字不写** —— 不写口径长句、不写断档说明、不加数据条，
就是一张纯排版表。缺的小时直接少一行，从时刻跳档能看出来。

用法：
    python chart_hourly.py --name 今天是太阳雨
    python chart_hourly.py --name 折月亮 --hours 12 --out .
"""
import argparse
import importlib.util
import os
import sys

import common
import monitor as dy
from chart_fonts import pick_font_factory, draw_num, spaced, INK, GREY, MID, HAIR

HERE = os.path.dirname(os.path.abspath(__file__))

xhs_mon = None
note_metric = None


def _load_xhs():
    """与 combine_charts 同一套懒加载：note平台模块不在就返回 None"""
    global xhs_mon, note_metric
    if xhs_mon is not None:
        return xhs_mon
    path = os.path.join(HERE, "note_monitor.py")
    if not os.path.isfile(path):
        return None
    spec = importlib.util.spec_from_file_location("note_monitor", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["note_monitor"] = mod
    spec.loader.exec_module(mod)
    xhs_mon = mod
    try:
        import note_metric as m
        note_metric = m
    except ImportError:
        note_metric = None
    return xhs_mon


def signed_int(v):
    """人数/讨论数用精确整数：这一列本来就精确到个位，
    套 fmt_people 会把 +12,204 写成「+1.2万」，几小时之间就分辨不出来了。"""
    if v is None:
        return "—"
    return ("+" if v >= 0 else "-") + "{:,}".format(abs(int(round(v))))


# 三个出图模块原来各有一份相同的 _load_json；实现收到 common.load_json。
# 别名必须留在模块上：tools/selftest_chart_week.py 会 monkeypatch 它。
_load_json = common.load_json


def _pick_topic(topics, name):
    """同名主题取数值高的那条（dsp平台允许两个 ch_id 同名，与合并图同一规矩）"""
    hits = [t for t in (topics or []) if str(t.get("name") or "").strip() == name]
    if not hits:
        return None
    return hits[0]


def _hour_bins(snaps, idx, lo=0.9, hi=1.5):
    """相邻快照折成整点档：{小时序号: (增量, 起点, 终点)}

    只有跨度落在 lo–hi 小时之间才算一档；漏采造成的大跨度直接丢掉，
    不摊、不并，缺就缺（用户 2026-11-08 定：数字要照实）。

    **键是「小时序号」（ts // 3600）而不是时间戳**：两个平台的采集任务是
    同一轮 Actions 里先后跑的，落在 11:01:23 和 11:01:12 这种差十几秒的
    时刻上，按时间戳取交集会一个都对不上（2026-11-08 踩过）。
    """
    out = {}
    pts = sorted([s for s in snaps if len(s) > idx], key=lambda s: s[0])
    for a, b in zip(pts, pts[1:]):
        if a[idx] is None or b[idx] is None:
            continue
        span = (b[0] - a[0]) / 3600.0
        if not (lo <= span <= hi):
            continue
        out[b[0] // 3600] = (b[idx] - a[idx], a[0], b[0])
    return out


def gather(name, hours=24):
    """返回 (rows, meta)。rows 按时间升序，每行四个平台/指标增量。"""
    _load_xhs()
    t_dy = _pick_topic(_load_json(dy.TOPICS_FILE) or [], name)
    t_x = None
    if xhs_mon is not None:
        t_x = _pick_topic(_load_json(os.path.join(HERE, "xhs_topics.json")) or [], name)
    # 这张图是「同一主题两个平台逐小时对照」，缺一边就没有意义，先把话说清楚
    if not t_dy and not t_x:
        raise SystemExit("监控列表里没有「%s」（dsp平台、note平台都没有）" % name)
    if not t_dy:
        raise SystemExit("「%s」只在dsp平台监控里没有：这张图要两个平台都有同名主题" % name)
    if not t_x:
        raise SystemExit("「%s」只在note平台监控里没有：这张图要两个平台都有同名主题" % name)

    hist = dy.load_history()
    snaps = hist.get(str(t_dy.get("ch_id"))) or []
    rows_dy = _hour_bins(snaps, 1)              # [ts, 播放量, 参与人数, 来源]
    users_dy = {k: v[0] for k, v in _hour_bins(
        [s for s in snaps if len(s) > 2 and s[2] is not None], 2).items()}

    xs_hist = xhs_mon.load_history()
    xs_snaps = xs_hist.get(str(t_x.get("page_id"))) or []
    rows_xhs = _hour_bins(xs_snaps, 1)          # [ts, 浏览量, 笔记数, 来源]
    users_xhs = {}
    # 讨论数：单独的采集文件，只认 App 网关的精确值
    if note_metric is not None:
        ser = note_metric.app_series().get(str(t_x.get("page_id"))) or []
        users_xhs = {k: v[0] for k, v in
                     _hour_bins([[ts, v] for ts, v in ser], 1).items()}

    keys = sorted(set(rows_dy) & set(rows_xhs))
    if keys:
        # 「最近 N 小时」按时间窗取，不按条数：漏采的小时本来就该少一行，
        # 硬凑 24 条会把窗口悄悄拉长到 28 小时，图上的区间就成了假的
        edge = rows_dy[keys[-1]][2] - hours * 3600
        keys = [k for k in keys if rows_dy[k][2] >= edge]
    if not keys:
        raise SystemExit("没有可用的整点档：两个平台都没数据，或时间对不上（%s）" % name)

    rows = []
    for k in keys:
        rows.append({
            "ts": rows_dy[k][2],                    # 时间标签用dsp平台那条的结束时刻
            "dy": rows_dy[k][0],
            "dy_ppl": users_dy.get(k),
            "xhs": rows_xhs[k][0],
            "xhs_ds": users_xhs.get(k),
        })
    miss = [h for h in range(keys[0], keys[-1] + 1) if h not in set(keys)]
    meta = {
        "name": name,
        "start": rows_dy[keys[0]][1],
        "end": rows_dy[keys[-1]][2],
        "n": len(rows),
        "missing": miss,
        "dy_cat": (t_dy or {}).get("category") or "",
    }
    return rows, meta


def render(rows, meta, out_dir, fonts):
    """版式照抄合并榜单图（combine_charts 的 _render）：同样的 1560 宽、88 边距、
    19px 字距 kicker、64px 大标题、3px 主横线、灰/黑两级列头、
    页脚「数据来源」+ observatrice 字标。只有列头换成「每小时 …」。
    用户 2026-11-08 定：多余的字不写 —— 断档说明、合计说明、口径长句全去掉。"""
    from PIL import Image, ImageDraw

    F = fonts
    W, M = 1560, 88
    RIGHT = W - M
    FAINT = (216, 216, 222)

    ROWH = 58
    TOP = 404                       # 第一行数据的顶边（列头 362 下方）
    H = TOP + len(rows) * ROWH + 128 + 96
    img = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(img)

    # ---------------- 顶部：kicker + 区间 + 大标题 ----------------
    kw = spaced(d, M, 128, "DOUYIN × XIAOHONGSHU · HOURLY", F(19), GREY, spacing=3)
    tr = "%s - %s" % (dy.ts_label(meta["start"]), dy.ts_label(meta["end"]))
    fs = 24
    while fs > 17 and d.textlength(tr, font=F(fs, True)) > RIGHT - (M + kw) - 30:
        fs -= 1
    d.text((RIGHT, 128), tr, font=F(fs, True), fill=(52, 52, 60), anchor="rm")
    d.text((M, 232), "%s · 每小时增长" % meta["name"], font=F(64, True), fill=INK, anchor="lm")
    d.line([M, 312, RIGHT, 312], fill=INK, width=3)

    # ---------------- 列位（右对齐，从右往左排） ----------------
    f_time, f_num, f_num_b = F(25), F(23), F(27, True)
    f_head, f_head_b = F(19), F(19, True)
    heads = [("每小时播放量", f_head_b, INK), ("每小时参与", f_head, MID),
             ("每小时浏览量", f_head_b, INK), ("每小时讨论", f_head, MID)]
    # 列宽按比例铺满整幅：主指标（带数据条）宽一点，人数列窄一点
    GAP = 40
    time_right = M + 170            # 左侧「日期 + 时刻」占 170，其余全部给数值列
    avail = RIGHT - (time_right + GAP) - GAP * 3
    weight = [0.34, 0.16, 0.34, 0.16]
    w_num = [avail * w for w in weight]
    x = time_right + GAP
    edges = []
    for w in w_num:
        edges.append((x, x + w))
        x += w + GAP
    c1_left, c1_right = edges[0]
    c2_left, c2_right = edges[1]
    c3_left, c3_right = edges[2]
    c4_left, c4_right = edges[3]
    assert c4_right <= RIGHT + 1, "右边放不下：%d" % c4_right

    # 平台分组（列头上方，与合并图一致）
    f_grp = F(27, True)
    d.text(((M + c2_right) / 2, 350), "dsp平台", font=f_grp, fill=(52, 52, 60), anchor="mm")
    d.text(((c3_left + c4_right) / 2, 350), "note平台", font=f_grp, fill=(52, 52, 60), anchor="mm")

    d.text((time_right, 388), "时间", font=f_head, fill=GREY, anchor="rm")
    for (txt, fnt, fill), xr in zip(heads, (c1_right, c2_right, c3_right, c4_right)):
        d.text((xr, 388), txt, font=fnt, fill=fill, anchor="rm")

    # ---------------- 行 ----------------
    y = TOP
    prev_day = None
    for i, r in enumerate(rows):
        cy = y + ROWH // 2
        day = dy.ts_label(r["ts"])[:5]
        if day != prev_day:
            d.text((M, cy), day, font=F(21, True), fill=MID, anchor="lm")
            prev_day = day
        d.text((time_right, cy), dy.ts_label(r["ts"])[6:], font=f_time,
               fill=(40, 40, 46), anchor="rm")

        draw_num(d, (c1_right, cy), dy.fmt_period(r["dy"]), f_num_b, INK, anchor="rm")
        draw_num(d, (c2_right, cy), signed_int(r["dy_ppl"]), f_num,
                 FAINT if r["dy_ppl"] is None else MID, anchor="rm")

        draw_num(d, (c3_right, cy), dy.fmt_period(r["xhs"]), f_num_b, INK, anchor="rm")
        draw_num(d, (c4_right, cy), signed_int(r["xhs_ds"]), f_num,
                 FAINT if r["xhs_ds"] is None else MID, anchor="rm")

        y += ROWH
        if i < len(rows) - 1:
            d.line([M, y - 1, RIGHT, y - 1], fill=HAIR, width=1)

    # ---------------- 合计 ----------------
    ppl_dy = [r["dy_ppl"] for r in rows if r["dy_ppl"] is not None]
    ds_x = [r["xhs_ds"] for r in rows if r["xhs_ds"] is not None]
    d.line([M, y, RIGHT, y], fill=INK, width=2)
    cy = y + 38
    d.text((M, cy), "合计", font=F(26, True), fill=INK, anchor="lm")
    draw_num(d, (c1_right, cy), dy.fmt_period(sum(r["dy"] for r in rows)),
             F(28, True), INK, anchor="rm")
    draw_num(d, (c2_right, cy), signed_int(sum(ppl_dy)) if ppl_dy else "—",
             F(24), MID, anchor="rm")
    draw_num(d, (c3_right, cy), dy.fmt_period(sum(r["xhs"] for r in rows)),
             F(28, True), INK, anchor="rm")
    draw_num(d, (c4_right, cy), signed_int(sum(ds_x)) if ds_x else "—",
             F(24), MID, anchor="rm")

    # ---------------- 页脚（与合并图同款，只留来源和字标） ----------------
    fy = cy + 92
    d.line([M, fy, RIGHT, fy], fill=INK, width=2)
    d.text((M, fy + 34), "数据来源：dsp平台主题页 / note平台主题", font=F(20), fill=GREY, anchor="lm")
    spaced(d, RIGHT, fy + 34, "observatrice", F(19), (182, 182, 192), spacing=3, right=True)

    os.makedirs(out_dir, exist_ok=True)
    safe = "".join(c for c in meta["name"] if c not in '\\/:*?"<>|').strip() or "主题"
    path = os.path.join(out_dir, "hourly_%s.png" % safe)
    img.convert("P", palette=Image.ADAPTIVE, colors=64).save(path, optimize=True)
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True, help="主题名（两个平台同名）")
    ap.add_argument("--hours", type=int, default=24, help="取最近多少个整点档，默认 24")
    ap.add_argument("--out", default=HERE)
    args = ap.parse_args()
    rows, meta = gather(args.name, args.hours)
    p = render(rows, meta, args.out, pick_font_factory())
    print("已生成 %s（%d 行，%s - %s）" % (
        p, meta["n"], dy.ts_label(meta["start"]), dy.ts_label(meta["end"])))


if __name__ == "__main__":
    main()
