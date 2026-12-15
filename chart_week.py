#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dsp平台播放量 · 逐小时新增（一周一张图）。

用户 2026-11-08：「图片数据从今天 0 点开始 只需要显示dsp平台播放量小时新增数据
一张图片显示一周的数据」。

所以这张图**只有dsp平台播放量一个指标**，按「天」分列、按「钟点」分行：
    ┌──┬──────┬──────┬──────┬──────┬──────┐
    │时│11-04 │11-05 │11-06 │11-07 │11-08 │
    ├──┼──────┼──────┼──────┼──────┼──────┤
    │00│  —   │+339万│+1,127│ +1,128│  —   │
    │01│+1,586│+335万│+2,202│ +1,122│+2,202│
    ...
每天那一列都从 00 点排到 23 点，今天只排到当前那一轮。

口径同 chart_hourly.py：
  · 只认整点档（相邻快照跨度 0.9–1.5 小时），漏采的钟点留「—」，不摊不并；
  · 增量 = 本档 − 上一档，与 App「较上次」同源；
  · 版式照抄合并榜单图（kicker / 64px 大标题 / 3px 主横线 / 发丝线 / observatrice）。

用法：
    python chart_week.py --name 今天是太阳雨
    python chart_week.py --name 折月亮 --days 7 --out .
"""
import argparse
import datetime as _dt
import json
import math
import os
import tempfile

import monitor as dy
from chart_fonts import pick_font_factory, draw_num, spaced, INK, GREY, MID, HAIR

import chart_hourly as ch

HERE = os.path.dirname(os.path.abspath(__file__))


MIN_HOURS = 6      # 一天有效钟点不足这么多，整列不画（多半是刚加主题 / 那天没采几轮）
RECORD_FIRST_DAY = "11-08"   # 太阳雨周报帖的首周起点；两层固定周块都从这里算


def even_hour_gate(now=None):
    """太阳雨任务门槛：只认北京时间的偶数整点（00、02、04 …）。

    2026-11-13 用户定：太阳雨周图 / 周报帖只跑偶数整点。两小时档本来就在偶数
    整点配齐，奇数整点跑一轮不会产生新档，只会多一次提交和一次豆瓣请求。
    `now` 可注入，自检不依赖当前钟点。
    """
    n = now or _dt.datetime.now(dy.CST)
    if n.tzinfo is None:
        n = n.replace(tzinfo=dy.CST)
    return n.astimezone(dy.CST).hour % 2 == 0


def span_bins(snaps, step=2, tol=0.45):
    """{(日期, 起始钟点): 增量} —— 每 step 小时一格。

    配对方式是「起始那条 → step 小时后的那条」（01 不连续地取相邻两条，
    云端漏一个钟点时相邻法会更碎）。跨度不在 step±tol 内就丢掉：
    17:01 → 19:01 是 2 小时且中间没采，算进去是对的；17:01 → 20:01 就不算。
    日期按**起始时刻**归属，所以 22-24 那格算在今天（跨午夜也还属今天）。
    """
    pts = sorted([s for s in snaps if len(s) > 1 and s[1] is not None], key=lambda s: s[0])
    # 每个小时桶保留**最贴近整点**的那条，而不是最后一条：采集漂移时（19:31、
    # 20:21 这种非整点轮），整点那条（18:01、20:01）才是档位配对的锚点，
    # 字典覆盖取最后一条会让档位错位丢档（2026-11-08 晚踩过：18-20/20-22 全空）。
    by_hour = {}
    for s in pts:
        b = s[0] // 3600
        if b not in by_hour or abs(s[0] - b * 3600) < abs(by_hour[b][0] - b * 3600):
            by_hour[b] = s
    out = {}
    for h, cur in by_hour.items():
        prev = by_hour.get(h - step)
        if not prev:
            continue
        span = (cur[0] - prev[0]) / 3600.0
        if not (step - tol <= span <= step + tol):
            continue
        lab = dy.ts_label(prev[0])                   # 归属看起点：北京时间 MM-DD HH:MM
        day, hh = lab[:5], int(lab[6:8])
        if hh % step:                                # 起点不在整档上（漏采错位），不硬凑
            continue
        out[(day, hh)] = (cur[1] - prev[1], prev[0], cur[0])
    return out


def _week_snaps(snaps, first, days):
    start = _dt.datetime.combine(first, _dt.time(), tzinfo=dy.CST)
    lo = (start - _dt.timedelta(days=1)).timestamp()
    # 昨日比较保留前一天；末日端点保留次日整个 00 点桶，沿用 span_bins 的漂移判据。
    hi = (start + _dt.timedelta(days=days, hours=1)).timestamp()
    return [s for s in snaps if lo <= s[0] < hi]


def gather(name, days=7, from_today=False, step=2,
           from_day=None, from_date=None, snaps=None):
    """{日期: {起始钟点: 增量}} + meta。只取dsp平台播放量。

    from_date（datetime.date）优先：固定从该日期起连续 days 天，跨年也按真实年份；
    from_today=True：列从数据最后一天起连续 days 天，未来留空；
    from_day='MM-DD'：按当前年份解析（跨年场景请用 from_date）。
    snaps 仅供内部传入快照；不传时仍读取实时历史。
    """
    t = ch._pick_topic(ch._load_json(dy.TOPICS_FILE) or [], name)
    if not t:
        raise SystemExit("dsp平台监控列表里没有「%s」" % name)
    if snaps is None:
        snaps = dy.load_history().get(str(t.get("ch_id"))) or []
    if from_date is not None:
        snaps = _week_snaps(snaps, from_date, days)
    bins = span_bins(snaps, step)
    if not bins:
        raise SystemExit("「%s」还没有可以配成 %d 小时档的快照" % (name, step))

    grid = {}
    for (day, hh), (v, _a, _b) in sorted(bins.items()):
        grid.setdefault(day, {})[hh] = v
    full_grid = grid                 # 裁剪前的全量，prev_slots 要从这里取（昨天可能在窗口外）
    # 跨年时 'MM-DD' 字符串排序会把 12-31 排在 01-03 后面；用每条 bin 的起始
    # 时间戳记下真实年份，取「最新的一天」和 labels 排序都按 (年, 月日) 来。
    day_years = {}
    for (day, _hh), (_v, a, _b) in bins.items():
        day_years[day] = _dt.datetime.fromtimestamp(a, dy.CST).year
    data_cur_day = max(grid, key=lambda d: (day_years.get(d, 0), d))
    latest_year = day_years.get(data_cur_day) or _dt.datetime.now(dy.CST).year
    latest_date = _dt.datetime.fromtimestamp(
        max(int(s[0]) for s in snaps), dy.CST).date()

    if from_date is not None:
        # 固定周块：列从 from_date 起连续 days 天；没有完整档的块直接判空
        d0 = from_date
        labels = [(d0 + _dt.timedelta(days=i)).strftime("%m-%d") for i in range(days)]
        grid = {d: v for d, v in grid.items() if d in labels}
        if not grid:
            raise SystemExit("「%s」在 %s 起的 %d 天里还没有配齐的快照"
                             % (name, from_date.strftime("%m-%d"), days))
        dropped = []
    elif from_day:
        # 指定起始日期（'11-07' 这种）：列从那天起连续 days 天，缺数据的日子照样占位
        mo, dd = (int(x) for x in from_day.split("-"))
        d0 = _dt.date(latest_year, mo, dd)
        if d0 > latest_date + _dt.timedelta(days=7):
            d0 = d0.replace(year=latest_year - 1)
        labels = [(d0 + _dt.timedelta(days=i)).strftime("%m-%d") for i in range(days)]
        grid = {d: v for d, v in grid.items() if d in labels}
        dropped = []
    elif from_today:
        # 就用数据里最后一天的日期往下排，别自己拼 strptime（会撞 70647 那个 warning）
        d0 = _dt.date(latest_year, int(data_cur_day[:2]), int(data_cur_day[3:]))
        labels = [(d0 + _dt.timedelta(days=i)).strftime("%m-%d") for i in range(days)]
        grid = {d: v for d, v in grid.items() if d in labels}
        dropped = []
    else:
        slots_per_day = 24 // step
        days_sorted = sorted(grid, key=lambda d: (day_years.get(d, 0), d))
        labels = [d for d in days_sorted
                  if len(grid[d]) >= max(2, slots_per_day // 3)][-days:]
        dropped = [d for d in days_sorted if d not in labels]
        grid = {d: v for d, v in grid.items() if d in labels}
        if not labels:
            raise SystemExit("「%s」没有足够完整的日子可画" % name)

    cur_day = max(grid, key=lambda d: (day_years.get(d, 0), d)) if grid else data_cur_day
    # 回帖的「较昨日同期」：用当前层最新一天反推昨天；再回 full_grid 取那天的档，
    # 因为 from_today / from_date 的窗口可能已经把昨天裁掉（2026-11-11 两层版保留）。
    if from_date is not None:
        mm0, dd0 = (int(x) for x in cur_day.split("-"))
        cur_date = _dt.date(from_date.year, mm0, dd0)
        if cur_date < from_date:
            cur_date = cur_date.replace(year=from_date.year + 1)
    else:
        mm0, dd0 = (int(x) for x in cur_day.split("-"))
        cur_date = _dt.date(latest_year, mm0, dd0)
    prev_day = (cur_date - _dt.timedelta(days=1)).strftime("%m-%d")
    prev_slots = dict(full_grid.get(prev_day) or {})

    kept = [(k, v) for k, v in sorted(bins.items()) if k[0] in grid]
    meta = {"name": name, "cur_day": cur_day, "days": labels, "step": step,
            "dropped": dropped, "cat": (t.get("category") or ""),
            # 昨日同期各档（未裁剪）：历史周报帖的同比基准，字段保留兼容旧数据
            "prev_day": prev_day, "prev_slots": prev_slots,
            "start": kept[0][1][1] if kept else None,     # 第一格的起点快照
            "end": kept[-1][1][2] if kept else None}      # 最后一格的终点快照
    return grid, meta


def _load_week_archive(path):
    try:
        with open(path, encoding="utf-8") as f:
            archive = json.load(f)
        if not isinstance(archive, dict):
            raise ValueError("顶层必须按 topic id 保存")
        for topic_id, entry in archive.items():
            if not topic_id or not isinstance(entry, dict):
                raise ValueError("主题档案格式错误")
            first = _dt.date.fromisoformat(entry["first_date"])
            if first.isoformat() != entry["first_date"]:
                raise ValueError("first_date 必须为 YYYY-MM-DD")
            if type(entry["days"]) is not int or entry["days"] <= 0:
                raise ValueError("days 必须为正整数")
            if not isinstance(entry["snaps"], list):
                raise ValueError("snaps 必须为原始快照列表")
            for s in entry["snaps"]:
                if not isinstance(s, list) or len(s) < 2:
                    raise ValueError("快照格式错误")
                if type(s[0]) not in (int, float) or not math.isfinite(s[0]):
                    raise ValueError("快照时间戳错误")
                if s[1] is not None and (type(s[1]) not in (int, float)
                                        or not math.isfinite(s[1])):
                    raise ValueError("快照播放量错误")
        return archive
    except FileNotFoundError:
        return {}
    except (ValueError, TypeError, KeyError, OverflowError) as e:
        raise ValueError("首周档案 %s 损坏：%s；请恢复文件后重试" % (path, e)) from e


def _merge_snaps(archived, live):
    by_ts = {s[0]: s for s in archived}
    by_ts.update((s[0], s) for s in live)
    return [by_ts[ts] for ts in sorted(by_ts)]


def _save_week_archive(path, topic_id, entry):
    # 渲染后重读，保留期间其它主题写入的内容；同时间戳本轮 live 优先。
    archive = _load_week_archive(path)
    old = archive.get(topic_id)
    if old:
        if (old["first_date"], old["days"]) != (entry["first_date"], entry["days"]):
            raise ValueError("首周档案 %s 的日期锚点已改变，停止覆盖" % path)
        entry = dict(entry, snaps=_week_snaps(
            _merge_snaps(old["snaps"], entry["snaps"]),
            _dt.date.fromisoformat(entry["first_date"]), entry["days"]))
    if old == entry:
        return
    archive[topic_id] = entry
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=os.path.dirname(os.path.abspath(path)),
                prefix="week_archive.", suffix=".tmp", delete=False) as f:
            tmp = f.name
            json.dump(archive, f, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)


def _first_date(first_day, latest_ts):
    """把 '11-08' 落成真实日期：用最新快照的年份；若因此落到未来，减一年。

    这样 2027 年 1 月跑周报帖时，'11-08' 不会被解析成 2027-11-08。
    """
    mo, dd = (int(x) for x in first_day.split("-"))
    latest = _dt.datetime.fromtimestamp(latest_ts, dy.CST)
    first = _dt.date(latest.year, mo, dd)
    if first > latest.date() + _dt.timedelta(days=7):
        first = first.replace(year=latest.year - 1)
    return first


def build_week_layers(name, first_day=RECORD_FIRST_DAY, days=7, step=2, now=None,
                      archive_path=None):
    """只读构建固定周块：首周 + 当前周，新周无完整档时保留上一周。"""
    layers, _topic_id, _entry = _build_week_layers(
        name, first_day, days, step, now, archive_path)
    return layers


def _build_week_layers(name, first_day, days, step, now, archive_path):
    archive = _load_week_archive(archive_path or os.path.join(HERE, "week_archive.json"))
    t = ch._pick_topic(ch._load_json(dy.TOPICS_FILE) or [], name)
    if not t:
        raise SystemExit("dsp平台监控列表里没有「%s」" % name)
    topic_id = str(t.get("ch_id"))
    live = dy.load_history().get(topic_id) or []
    entry = archive.get(topic_id)
    available = live or (entry["snaps"] if entry else [])
    if not available:
        raise SystemExit("「%s」还没有任何快照" % name)
    latest = max(int(s[0]) for s in available)
    if entry:
        first = _dt.date.fromisoformat(entry["first_date"])
        if days != entry["days"]:
            raise ValueError("「%s」首周档案已固定为 %d 天" % (name, entry["days"]))
    else:
        first = _first_date(first_day, latest)
    snaps = _week_snaps(_merge_snaps(entry["snaps"] if entry else [], live), first, days)
    entry = {"first_date": first.isoformat(), "days": days, "snaps": snaps}
    today = now or _dt.datetime.now(dy.CST).date()
    if isinstance(today, _dt.datetime):
        today = today.date()
    latest_date = _dt.datetime.fromtimestamp(latest, dy.CST).date()
    if today < first or latest_date < first:
        k = 0
    else:
        k = min((today - first).days // 7, (latest_date - first).days // 7)
    k = max(0, k)

    grid, meta = gather(name, days, step=step, from_date=first, snaps=snaps)
    layers = [{"grid": grid, "meta": meta,
               "label": "第 1 周 · 首周记录（固定）",
               "note": "首周固定，不随日期滚动"}]
    # 2026-11-14 用户定：逐周向上叠加——第 2 周在第 1 周上方，第 3 周再往上叠，
    # 每周一块固定不滚动。layers 按时间正序（首周最老），渲染时反转让最新周在最上。
    for idx in range(1, k + 1):
        start = first + _dt.timedelta(days=7 * idx)
        try:
            grid, meta = gather(name, days, step=step, from_date=start, snaps=live)
        except SystemExit:
            continue
        layers.append({"grid": grid, "meta": meta,
                       "label": "第 %d 周（固定）" % (idx + 1)})
    return layers, topic_id, entry


def _fmt_week(v):
    """太阳雨周图的数字：去掉「万」，单位在图头统一写「单位：万」。

    2026-11-14 用户要求周表数字不带千分位逗号（+3,438 → +3438）；
    2026-11-15 进一步要求正数不带加号（+3438 → 3438）。
    出图工作台也复用这个函数，保持两边一致。
    """
    if v is None:
        return "—"
    s = dy.fmt_period(v)
    if s.endswith("万"):
        s = s[:-1]
    s = s.replace(",", "")
    return s[1:] if s.startswith("+") else s


def render(grid, meta, out_dir, fonts):
    from PIL import Image, ImageDraw

    F = fonts
    W, M = 1000, 60        # 2026-11-15 用户要求宽度收缩到 1000
    RIGHT = W - M
    FAINT = (200, 200, 208)

    days = meta["days"]
    step = meta.get("step", 2)
    slots = list(range(0, 24, step))
    LBL = 86                                   # 左侧「时段」列
    GAPC = 14
    colw = (RIGHT - (M + LBL + GAPC)) / len(days)
    ROWH = 60
    LINE_Y = 288                               # 大标题下的粗横线
    HEAD_BAND = 54                             # 列头带的高度（贴着字，别留太大空隙）
    RULE_Y = LINE_Y + HEAD_BAND                # 列头下的横线
    HEAD_Y = (LINE_Y + RULE_Y) // 2            # 列头夹在两根横线中间：垂直居中
    # 2026-11-14 用户反馈：中间数据距「时段」和「合计」的留白要一致。
    # 把原先第一行上方 28px 的空白拆成上下各 15.5/12.5，合计线仍在 1090，
    # 图高保持 1226，不改变列宽和字号。
    TOP = RULE_Y + 15.5                        # 第一行顶边
    BODY_PAD = 12.5                            # 最后一行底边到合计线
    # 底部三段间距写成常量：合计横线 -> 合计文字 -> 页脚横线 -> 页脚文字。
    # 之前页脚离合计有 88px，看着像表格没画完底下空一截（用户 2026-11-08 反馈）
    TOT_OFF = 30            # 合计横线 -> 合计文字（与 FOOT_OFF 相等则正好居中）
    FOOT_OFF = 30           # 合计文字 -> 页脚横线
    FOOT_TXT = 32           # 页脚横线到数据来源
    BOTTOM = 44             # 页脚文字到下边缘（别贴着切边）
    H = int(TOP + len(slots) * ROWH + BODY_PAD + TOT_OFF + FOOT_OFF + FOOT_TXT + BOTTOM)
    img = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(img)

    # ---------------- 顶部 ----------------
    kw = spaced(d, M, 116, "DOUYIN", F(20), GREY, spacing=3)
    tr = "%s - %s" % (dy.ts_label(meta["start"]), dy.ts_label(meta["end"]))
    fs = 26
    while fs > 17 and d.textlength(tr, font=F(fs, True)) > RIGHT - (M + kw) - 30:
        fs -= 1
    d.text((RIGHT, 116), tr, font=F(fs, True), fill=(52, 52, 60), anchor="rm")
    d.text((M, 214), meta["name"], font=F(60, True), fill=INK, anchor="lm")
    d.text((RIGHT, 252), "单位：万", font=F(18), fill=GREY, anchor="rm")
    d.line([M, LINE_Y, RIGHT, LINE_Y], fill=INK, width=3)

    # ---------------- 列头 ----------------
    x_lbl = M + LBL / 2                        # 左侧标签列的水平中心
    d.text((x_lbl, HEAD_Y), "时段", font=F(21), fill=GREY, anchor="mm")
    for i, day in enumerate(days):
        x = M + LBL + GAPC + colw * i + colw
        d.text((x, HEAD_Y), day, font=F(22, True), fill=(52, 52, 60), anchor="rm")
    d.line([M, RULE_Y, RIGHT, RULE_Y], fill=INK, width=2)

    # ---------------- 网格 ----------------
    y = TOP
    f_hour = F(23)
    f_val = F(27, True)
    cur_day = meta.get("cur_day") or days[-1]
    last_hh = max(grid.get(cur_day, {}) or {-1})
    for si, hh in enumerate(slots):
        cy = y + ROWH // 2
        d.text((x_lbl, cy), "%02d-%02d" % (hh, hh + step),
               font=f_hour, fill=MID, anchor="mm")
        for i, day in enumerate(days):
            v = grid.get(day, {}).get(hh)
            x = M + LBL + GAPC + colw * i + colw
            if v is None:
                # 还没到的那几天整列留白；今天里比「已采到的最后一格」还晚的也留白。
                # 剩下的空档才是真漏采，画「—」
                if day > cur_day:
                    continue
                if day == cur_day and hh > last_hh:
                    continue
                d.text((x, cy), "—", font=f_val, fill=FAINT, anchor="rm")
            else:
                draw_num(d, (x, cy), _fmt_week(v), f_val, INK, anchor="rm")
        y += ROWH
        if si < len(slots) - 1:
            d.line([M, y - 1, RIGHT, y - 1], fill=HAIR, width=1)

    # ---------------- 合计 ----------------
    total_y = y + BODY_PAD
    d.line([M, total_y, RIGHT, total_y], fill=INK, width=2)
    cy = total_y + TOT_OFF
    d.text((x_lbl, cy), "合计", font=F(26, True), fill=INK, anchor="mm")
    for i, day in enumerate(days):
        if day > cur_day:
            continue                       # 还没到的日子不写合计
        vals = [v for v in grid.get(day, {}).values() if v is not None]
        x = M + LBL + GAPC + colw * i + colw
        draw_num(d, (x, cy), _fmt_week(sum(vals)) if vals else "—",
                 F(29, True), INK, anchor="rm")

    # ---------------- 页脚 ----------------
    fy = cy + FOOT_OFF
    d.line([M, fy, RIGHT, fy], fill=INK, width=2)
    d.text((M, fy + FOOT_TXT), "数据来源：dsp平台主题页", font=F(21), fill=GREY, anchor="lm")
    spaced(d, RIGHT, fy + FOOT_TXT, "observatrice", F(19), (182, 182, 192), spacing=3, right=True)

    os.makedirs(out_dir, exist_ok=True)
    safe = "".join(c for c in meta["name"] if c not in '\\/:*?"<>|').strip() or "主题"
    path = os.path.join(out_dir, "week_%s.png" % safe)
    img.convert("P", palette=Image.ADAPTIVE, colors=64).save(path, optimize=True)
    return path


def render_week_stack(layers, out_dir, fonts):
    """固定周块自上而下堆叠成一张 PNG：最新周在最上、首周在最下。

    layers 按时间正序（首周在最老），这里反转成显示顺序（新 → 旧）。
    版式与首周单层图一致：每层自己的表头、12 个两小时档、合计行；
    层间写一句「新的一周从上方叠加，已有各周固定保留」。
    """
    from PIL import Image, ImageDraw

    F = fonts
    W, M = 1000, 60        # 与单层图一致：宽度收到 1000
    RIGHT = W - M
    FAINT = (200, 200, 208)
    LBL = 86
    GAPC = 14
    ROWH = 46
    SLOTS = list(range(0, 24, 2))
    # 2026-11-15 用户定：删除「周报帖周图」和每层日期区间，只保留顶部总日期；
    # 行高、层间距和上下留白一起收紧。
    # 每层统一为「表头 1 行 + 12 个时段 + 合计 1 行」，14 行同高，避免行距忽大忽小。
    LAYER_H = ROWH * (len(SLOTS) + 2)
    HEAD_TOP = 206
    FOOT_H = ROWH
    H = HEAD_TOP + len(layers) * LAYER_H + FOOT_H

    def draw_layer(dd, y, layer):
        meta = layer["meta"]
        days = meta["days"]
        grid = layer["grid"]
        cur_day = meta.get("cur_day") or days[-1]
        last_hh = max((grid.get(cur_day) or {-1}))
        colw = (RIGHT - (M + LBL + GAPC)) / len(days)

        hcy = y + ROWH // 2
        dd.text((M + LBL / 2, hcy), "时段", font=F(19), fill=GREY, anchor="mm")
        for i, day in enumerate(days):
            x = M + LBL + GAPC + colw * i + colw
            dd.text((x, hcy), day, font=F(20, True),
                    fill=INK if day == cur_day else (52, 52, 60), anchor="rm")
        dd.line([M, y + ROWH, RIGHT, y + ROWH], fill=INK, width=2)
        y += ROWH

        for hh in SLOTS:
            cy = y + ROWH // 2
            dd.text((M + LBL / 2, cy), "%02d-%02d" % (hh, hh + 2),
                    font=F(18), fill=MID, anchor="mm")
            for i, day in enumerate(days):
                x = M + LBL + GAPC + colw * i + colw
                if day > cur_day:
                    continue
                v = (grid.get(day) or {}).get(hh)
                if v is None:
                    if day == cur_day and hh > last_hh:
                        continue
                    dd.text((x, cy), "—", font=F(21), fill=FAINT, anchor="rm")
                else:
                    draw_num(dd, (x, cy), _fmt_week(v), F(21, True),
                             INK, anchor="rm")
            y += ROWH
            dd.line([M, y, RIGHT, y], fill=HAIR, width=1)

        dd.line([M, y, RIGHT, y], fill=INK, width=2)
        cy = y + ROWH // 2
        dd.text((M + LBL / 2, cy), "合计", font=F(22, True), fill=INK, anchor="mm")
        for i, day in enumerate(days):
            if day > cur_day:
                continue
            x = M + LBL + GAPC + colw * i + colw
            vals = [v for v in (grid.get(day) or {}).values() if v is not None]
            draw_num(dd, (x, cy), _fmt_week(sum(vals)) if vals else "—",
                     F(23, True), INK, anchor="rm")
        # 合计行也要有下边线，文字夹在上下两根线中间；这根线同时作为层分隔线
        dd.line([M, y + ROWH, RIGHT, y + ROWH], fill=INK, width=2)
        return y + ROWH

    img = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(img)
    name = layers[0]["meta"]["name"]
    # 右上角沿用单层图的「实际覆盖时间」：首层第一格起点 → 最新层最后一格终点。
    # 不再只写日期，避免和单层图的 HH:MM 口径不一致。
    starts = [l["meta"].get("start") for l in layers if l["meta"].get("start") is not None]
    ends = [l["meta"].get("end") for l in layers if l["meta"].get("end") is not None]
    tr = "%s - %s" % (dy.ts_label(min(starts)), dy.ts_label(max(ends)))
    fs = 22
    while fs > 17 and d.textlength(tr, font=F(fs, True)) > RIGHT - (M + 170):
        fs -= 1
    d.text((M, 92), "DOUYIN", font=F(20), fill=GREY, anchor="lm")
    d.text((RIGHT, 92), tr, font=F(fs, True), fill=(52, 52, 60), anchor="rm")
    d.text((M, 160), name, font=F(60, True), fill=INK, anchor="lm")
    # 单位到顶部粗线的距离，和表格数字到各自行线的距离保持一致（半个行高）
    d.text((RIGHT, 183), "单位：万", font=F(18), fill=GREY, anchor="rm")
    d.line([M, 206, RIGHT, 206], fill=INK, width=3)

    y = HEAD_TOP
    for layer in layers:
        y = draw_layer(d, y, layer)

    # 页脚不再另画一条横线：最后一层的合计下边线就是页脚上边线，
    # 文字和表格数字共用同一个 46px 行高，避免底部出现两根线。
    d.text((M, y + ROWH // 2), "数据来源：dsp平台主题页",
           font=F(20), fill=GREY, anchor="lm")
    spaced(d, RIGHT, y + ROWH // 2, "observatrice", F(19), (182, 182, 192),
           spacing=3, right=True)

    os.makedirs(out_dir, exist_ok=True)
    safe = "".join(c for c in name if c not in '\\/:*?"<>|').strip() or "主题"
    path = os.path.join(out_dir, "week_%s.png" % safe)
    img.convert("P", palette=Image.ADAPTIVE, colors=64).save(path, optimize=True)
    return path


def build_record_chart(name, first_day=RECORD_FIRST_DAY, days=7, step=2,
                       out_dir=HERE, fonts=None):
    """生成周报帖图；返回 (路径, 当前周 grid, 当前周 meta)。

    2026-11-14 用户定：逐周向上叠加——最新周在最上、首周在最下，
    每周一块固定不滚动；只有首周时沿用旧版单层 render。
    当前周（layers[-1]）给回帖取最新时段用。
    """
    archive_path = os.path.join(out_dir, "week_archive.json")
    layers, topic_id, entry = _build_week_layers(
        name, first_day, days, step, None, archive_path)
    if not layers:
        raise SystemExit("「%s」没有可画的周块" % name)
    F = fonts or pick_font_factory()
    if len(layers) == 1:
        path = render(layers[0]["grid"], layers[0]["meta"], out_dir, F)
    else:
        path = render_week_stack(list(reversed(layers)), out_dir, F)
    _save_week_archive(archive_path, topic_id, entry)
    cur = layers[-1]
    return path, cur["grid"], cur["meta"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--step", type=int, default=2, help="每几小时一档，默认 2")
    ap.add_argument("--from", dest="from_day", default=None,
                    help="起始日期 MM-DD（如 11-07），列从这天起连续 --days 天")
    ap.add_argument("--from-today", action="store_true",
                    help="列从今天起连续 days 天（今天在最左），没到的日子留空")
    ap.add_argument("--two-weeks", action="store_true",
                    help="周报帖两层版：首周固定 + 当前周固定（满 7 天后换下一周）")
    ap.add_argument("--even-only", action="store_true",
                    help="太阳雨任务门槛：只在北京时间偶数整点生成（奇数整点直接跳过）")
    ap.add_argument("--out", default=HERE)
    a = ap.parse_args()
    if a.even_only and not even_hour_gate():
        n = _dt.datetime.now(dy.CST)
        print("太阳雨任务门槛：北京 %02d:%02d 是奇数整点，跳过出图（等下一个偶数整点）"
              % (n.hour, n.minute))
        return
    if a.two_weeks:
        # --from 是首周起点；第二层由 build_week_layers 按真实日期自动跟当前周
        first = a.from_day or RECORD_FIRST_DAY
        p, grid, meta = build_record_chart(
            a.name, first_day=first, days=a.days, step=a.step, out_dir=a.out)
        print("已生成 %s（两层版；当前层 %s - %s）"
              % (p, meta["days"][0], meta["days"][-1]))
        return
    grid, meta = gather(a.name, a.days, from_today=a.from_today, step=a.step,
                        from_day=a.from_day)
    p = render(grid, meta, a.out, pick_font_factory())
    print("已生成 %s（%d 天：%s，%s - %s）" % (
        p, len(meta["days"]), "、".join(meta["days"]),
        dy.ts_label(meta["start"]), dy.ts_label(meta["end"])))
    if meta.get("dropped"):
        print("  没画的天（有效钟点 < %d）：%s" % (MIN_HOURS, "、".join(meta["dropped"])))


if __name__ == "__main__":
    main()
