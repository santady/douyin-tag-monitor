#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨模块共用的小工具（纯标准库）：JSON 读取、入参解析、采样、历史快照的 gzip 读写。

这些函数原来在多个模块里各有一份**逐行相同**的副本（2026-11-15 收拢）：

  · load_json    ← chart_hourly / chart_studio / combine_charts 的 _load_json
  · parse_cats   ← server / note_server
  · thin         ← server / note_server 的 _thin
  · load_history ← monitor / note_monitor
  · save_history ← monitor / note_monitor

只做「搬运」：签名、返回值、异常行为都保持原样。调用方仍保留同名薄包装
（`_load_json` 会被自检 monkeypatch，名字不能消失，见 tools/selftest_chart_week.py）。

注意：这里只放**与口径无关**的东西。增量、环比、格式化仍归 topic_math.py，
两边的边界别混。
"""
import gzip
import json
import os
import time


# ---------------------------------------------------------------- JSON

def load_json(path, default=None):
    """读一个 UTF-8 JSON 文件；不存在/读坏都返回 default（不抛异常）。

    只给「有没有都行」的只读配置用（主题库、归档）。历史快照不能走这里：
    读坏了必须中止本轮，交给 load_history。
    """
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


# ---------------------------------------------------------------- 入参解析

def parse_cats(raw, fallback):
    """多分类入参：数组或逗号分隔字符串；没给就退回主分类"""
    if isinstance(raw, (list, tuple)):
        out = [str(x).strip() for x in raw if str(x).strip()]
    else:
        out = [x.strip() for x in str(raw or "").split(",") if x.strip()]
    return out or [fallback]


# ---------------------------------------------------------------- 采样

def thin(pts, n=24):
    """把序列抽到最多 n 个点（保留首尾）。

    列表里那条迷你曲线只有 52px 宽。45 个点意味着三个点挤在一个像素上，肉眼完全
    看不出区别，却让 /api/state 白白多传 40KB —— 浏览器解析、绘制也跟着慢。
    24 个点（约 2px 一个）已经比像素密度更细了。
    """
    if len(pts) <= n:
        return pts
    step = (len(pts) - 1) / float(n - 1)
    return [pts[int(round(i * step))] for i in range(n)]


# ---------------------------------------------------------------- 历史快照落盘

def load_history(path, legacy_path=None):
    """读 gzip 历史快照；不存在返回空。

    gzip 损坏时改名 .bad 并**中止本轮**——拿空历史往下走，save_history 会把
    几十天的数据覆盖成只剩本轮，采集越「成功」丢得越干净。
    legacy_path：合并前的明文 JSON（老仓库迁移期兼容），gzip 不存在时才读。
    """
    if os.path.isfile(path):
        try:
            with gzip.open(path, "rt", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:                       # noqa: BLE001
            bad = path + ".bad-%d" % int(time.time())
            try:
                os.rename(path, bad)
            except OSError:
                bad = path + "（改名失败）"
            raise SystemExit(
                "!! %s 损坏（%r），已改名为 %s。本轮中止以保护历史；"
                "从 git 上一轮提交恢复该文件后重跑。" % (path, e, bad))
    if legacy_path and os.path.isfile(legacy_path):
        try:
            with open(legacy_path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:                            # noqa: BLE001
            return {}
    return {}


def save_history(path, history):
    """写 gzip（体积约为明文 1/5）。mtime=0 让相同内容产生相同字节，避免无意义提交。

    先写 .tmp 再 os.replace：直接往目标文件里写，进程在这几十毫秒里被超时/取消
    杀掉就会留下半截 gzip —— 下一轮 load_history 判它损坏并中止。替换是原子的，
    最坏只是这轮没更新。
    """
    data = json.dumps(history, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")
    tmp = path + ".tmp"
    with open(tmp, "wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=9, mtime=0) as f:
            f.write(data)
    os.replace(tmp, path)
