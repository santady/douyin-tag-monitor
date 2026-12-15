#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dsp平台 / note平台控制台共用的单主题异常段分析（锚点推进 + MAD 稳健基线）。

server.analyze 与 note_server.anomaly 原是两份逐行同构的 ~110 行实现，只有
阈值、主键名和回落段的入列口径不同 —— note平台那份还把回落段重复入列了一次
（flush_decline 与 DROP_MIN 循环各 append 一遍，同一段回落会在列表里出现两次，
与它自己 docstring 的「回落 ≥10 万单列」相矛盾）。2026-11-14 抽到这里：
区间折算 / 基线 / 分段只写一遍；阈值、输出形状、drop_count 口径仍归各控制台。

口径（与原 server.analyze 逐项一致）：
  1) 相邻快照折成「每小时增速」，间隔 <1h（手动连点）或 >6h（跨断档）的跳过
  2) 基线取该主题自身增速的**中位数**，离散度用 **MAD** 折稳健标准差
  3) 连续几个区间同时远超基线，合并成一段
  4) 增长率为负的回落也算异常（kind="drop"），幅度够 drop_min 才单列
  5) 「锚点」推进：播放量没变或倒扣时不动锚点，把停滞期并进下一段，
     flat 记这段里完全没变化的时长（涨得猛但前面一直不动，更像补涨）
"""
from __future__ import annotations


def _median(xs):
    s = sorted(xs)
    n = len(s)
    if not n:
        return 0.0
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0


def analyze_snaps(pts, *, id_key, id_val, name, cat, cats,
                  z, mult, min_delta, drop_min):
    """单主题异常段分析。pts 是当天（或参与判定的时间窗）内的快照，升序。

    只做统计判断；返回结构化结果，哪些段进列表、计数口径、输出形状都归调用方：
      spikes     够门槛的持续尖峰段（相邻离群区间合并，kind="spike"）
      drops      够 drop_min 的回落段（kind="drop"，不参与尖峰的 z 分数判断）
      raw_drops  全部回落 (高点ts, 低点ts, 跌幅) —— drop_count 这类总账用它
      n_iv / stale   区间数 / 停滞区间数
      judged     是否攒够 6 个区间参与判定
    当天没有正增长（base <= 0）时 spikes/drops 为空、judged 仍如实给出
    ——与原 server.analyze 的行为一致。
    """
    ivs, stale = [], 0
    raw_drops = []
    decline = []            # [高点 (ts,value), 低点 (ts,value)]；连续下探合成一段

    def flush_decline():
        """把正在下探的这一段结掉。连续几轮都更低只更新低点，不重复计数。"""
        if decline:
            dd = decline[1][1] - decline[0][1]
            raw_drops.append((decline[0][0], decline[1][0], dd))
            del decline[:]

    anchor, flat, prev = pts[0], 0.0, pts[0][0]
    for b in pts[1:]:
        h = (b[0] - anchor[0]) / 3600.0
        if h < 1.0:
            continue                               # 手动「取一次」留下的密集点，不代表这个时段的常态
        if h > 6:
            flush_decline()                        # 断档太久，跨过这段的下探不合并
            anchor, flat, prev = b, 0.0, b[0]      # 断档太久分不清归属，重新起算
            continue
        d = b[1] - anchor[1]
        if d < 0:
            if not decline:
                decline.extend([(anchor[0], anchor[1]), (b[0], b[1])])
            elif b[1] < decline[1][1]:
                decline[1] = (b[0], b[1])          # 又探了新低，只挪低点
            stale += 1
            flat += (b[0] - prev) / 3600.0
            prev = b[0]
            continue
        if d == 0:
            stale += 1
            flat += (b[0] - prev) / 3600.0
            prev = b[0]
            continue
        flush_decline()                            # 涨回高点，这轮下探到此为止
        ivs.append((anchor[0], b[0], d, h, flat))
        anchor, flat, prev = b, 0.0, b[0]
    flush_decline()

    judged = len(ivs) >= 6
    if not judged:
        return {"spikes": [], "drops": [], "raw_drops": raw_drops,
                "n_iv": len(ivs), "stale": stale, "judged": False}

    base = _median([d / h for _, _, d, h, _ in ivs])
    if base <= 0:
        return {"spikes": [], "drops": [], "raw_drops": raw_drops,
                "n_iv": len(ivs), "stale": stale, "judged": True}
    sigma = 1.4826 * _median([abs(d / h - base) for _, _, d, h, _ in ivs])
    if sigma <= 0:
        sigma = base * 0.25

    head = {id_key: id_val, "name": name, "cat": cat, "cats": cats}
    segs_drops: list[dict] = []
    segs_spikes: list[dict] = []

    # 回落先入列：它不参与「尖峰」那套 z 分数/倍数判断，只看掉了多少
    for (t1, t2, dd) in raw_drops:
        if dd > -drop_min:
            continue
        hh = (t2 - t1) / 3600.0
        segs_drops.append({**head,
                           "start": t1, "end": t2, "hours": round(hh, 1),
                           "delta": dd,
                           "ratio": round((dd / hh) / base, 1) if hh else 0.0,
                           "excess": int(dd - base * hh),
                           "flat": 0.0,
                           "kind": "drop"})

    flagged = []
    for i, (t1, t2, d, h, _) in enumerate(ivs):
        r = d / h
        # 三条同时成立才算：统计上离群、至少是常态的 mult 倍、绝对量到 min_delta。
        # 只卡倍数会把小主题几十万的正常抖动当成异常；只卡绝对量则漏掉小主题的大比例异动
        if (r - base) / sigma >= z and r >= base * mult and d >= min_delta:
            flagged.append(i)

    groups = []
    for i in flagged:
        if groups and i - groups[-1][-1] <= 2:
            groups[-1].append(i)
        else:
            groups.append([i])
    for g in groups:
        t_start, t_end = ivs[g[0]][0], ivs[g[-1]][1]
        hours = (t_end - t_start) / 3600.0
        delta = sum(ivs[i][2] for i in g)
        peak = max(ivs[i][2] / ivs[i][3] for i in g)
        segs_spikes.append({**head,
                            "start": t_start, "end": t_end, "hours": round(hours, 1),
                            "delta": delta,
                            "ratio": round(peak / base, 1),
                            # 超出常态的那部分，才是「多出来的量」
                            "excess": int(delta - base * hours),
                            # 段内完全没变化的时长：接近整段就别急着说注水，先怀疑补涨
                            "flat": round(max(ivs[i][4] for i in g), 1),
                            "kind": "spike"})

    return {"spikes": segs_spikes, "drops": segs_drops, "raw_drops": raw_drops,
            "n_iv": len(ivs), "stale": stale, "judged": True}
