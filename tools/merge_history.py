#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""history / xhs_history / 讨论数轮次的并集合并（提交前最后一道数据闸）。

背景：多条链路并行时（Actions 采集、Gitee 镜像、本地手动、rebase），后提交的
数据文件会**整文件覆盖**先提交的，快照被静默挤掉——2026-11-08 一晚就丢了
18:01 / 19:31 / 19:52 / 20:01 四条，图上出现本不该有的空档。

2026-11-11 起不再只管dsp平台：
  · `history.json.gz`           主题键 → 快照数组，按 (ch_id, 时间戳) 并集
  · `xhs_history.json.gz`       主题键 → 快照数组，按 (page_id, 时间戳) 并集
  · `xhs_topic_discuss.json.gz` 轮次键 → 该轮记录数组，按轮次 + page_id 并集

规则：
  · 同主题同时间戳视为同一条（不覆盖本地已有）；ref 里有、本地没有的补进来
  · ref 里有而本地整个主题键缺失的，只补**当前主题库里还活着的主题**
  · 主题库读不到或为空时不做过滤（保护历史，沿用 prune_history 的语义）
  · 本地文件缺失时直接从 ref 恢复；本地文件损坏时中止（不能拿空历史覆盖几十天）
  · gzip 固定 mtime=0，内容相同就产生相同字节，不制造无意义提交

用法（monitor.yml 的提交步骤里、git add 之前）：
    git fetch origin main || true
    python tools/merge_history.py origin/main

本地预览（不写文件）：
    python tools/merge_history.py origin/main --dry-run
"""
import argparse
import gzip
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOPICS = os.path.join(ROOT, "topics.json")

# 与 note_topic_discuss.KEEP_ROUNDS 保持一致：每小时一轮 → 360 轮 = 15 天。
DISCUSS_KEEP = 360

SPECS = (
    {"name": "douyin", "file": "history.json.gz",
     "topics": "topics.json", "id_field": "ch_id", "kind": "snapshots"},
    {"name": "xhs", "file": "xhs_history.json.gz",
     "topics": "xhs_topics.json", "id_field": "page_id", "kind": "snapshots"},
    {"name": "xhs_discuss", "file": "xhs_topic_discuss.json.gz",
     "topics": None, "id_field": "page_id", "kind": "rounds"},
)


def _path(fname):
    return os.path.join(ROOT, fname)


def _parse(raw, fname):
    """bytes → dict；gzip / 明文都吃（旧明文文件迁移期还在）。"""
    if fname.endswith(".gz"):
        raw = gzip.decompress(raw)
    d = json.loads(raw.decode("utf-8"))
    if not isinstance(d, dict):
        raise ValueError("顶层不是对象")
    return d


def load_ref(ref, fname="history.json.gz"):
    """读远端引用里的文件；读不到 / 损坏只告警，返回 {}（本地数据仍可提交）。"""
    raw = subprocess.run(["git", "show", "%s:%s" % (ref, fname)],
                         cwd=ROOT, capture_output=True)
    if raw.returncode != 0 or not raw.stdout:
        print("merge_history: %s:%s 读不到，跳过这一份（%s）"
              % (ref, fname, raw.stderr.decode("utf-8", "ignore")[:100].strip()))
        return {}
    try:
        return _parse(raw.stdout, fname)
    except Exception as e:                       # noqa: BLE001
        print("merge_history: %s:%s 解析失败（%s），跳过这一份" % (ref, fname, e))
        return {}


def load_path(path):
    """读工作区文件；不存在返回 {}，损坏则中止（拿空历史覆盖不可回滚）。"""
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "rb") as f:
            return _parse(f.read(), path)
    except Exception as e:                       # noqa: BLE001
        raise SystemExit("!! %s 损坏（%r）。本轮中止以保护历史；"
                         "从 git 上一轮提交恢复该文件后重跑。" % (path, e))


def save_path(path, data):
    """原子写；gzip 固定 mtime=0，相同内容 → 相同字节。"""
    raw = json.dumps(data, ensure_ascii=False,
                     separators=(",", ":")).encode("utf-8")
    tmp = path + ".tmp"
    if path.endswith(".gz"):
        with open(tmp, "wb") as f:
            with gzip.GzipFile(fileobj=f, mode="wb", compresslevel=9, mtime=0) as gz:
                gz.write(raw)
    else:
        with open(tmp, "wb") as f:
            f.write(raw)
    os.replace(tmp, path)


def live_ids(topics_path=None, field="ch_id"):
    """当前主题库的 id 集合；读不到或为空返回 None（= 不过滤，保护历史）。"""
    path = topics_path or TOPICS
    try:
        with open(path, "r", encoding="utf-8") as f:
            topics = json.load(f)
        live = {str(t.get(field, "")).strip() for t in topics
                if str(t.get(field, "")).strip()}
        return live or None
    except Exception as e:                       # noqa: BLE001
        print("merge_history: %s 读不了（%s），本轮跳过孤儿键过滤"
              % (os.path.basename(path), e))
        return None


def merge(base, local, live):
    """按 (主题, 时间戳) 取并集，并按 live 清掉已删主题键。

    不修改传入的 base / local，返回 (merged, added, dropped_keys)。
    live=None 时不做孤儿键过滤（主题库不可用时的保护）。
    """
    out = {ch: list(arr) for ch, arr in local.items()}
    added = 0
    for ch, arr in out.items():
        have = {int(s[0]) for s in arr}
        for s in base.get(ch, []):
            try:
                ts = int(s[0])
            except (TypeError, ValueError):
                continue
            if ts not in have:
                arr.append(s)
                have.add(ts)
                added += 1
        arr.sort(key=lambda s: int(s[0]))
    for ch, arr in base.items():
        if ch not in out:
            if live is not None and ch not in live:
                continue
            out[ch] = list(arr)
            added += len(arr)
    dropped = 0
    if live is not None:
        for ch in [k for k in out if k not in live]:
            out.pop(ch)
            dropped += 1
    return out, added, dropped


def merge_rounds(base, local, keep=DISCUSS_KEEP):
    """讨论数按「轮次时间戳 → 该轮记录」并集。

    同一轮两边都有（采集重叠 / 手动与云端撞车）时按 page_id 去重、本地优先，
    不重排已有行；只保留最近 keep 轮（与 note_topic_discuss 的 720 轮一致）。
    已删主题的历史行保留：文件按轮次存，删主题不影响下游按当前列表取数。
    """
    out = {k: list(v) for k, v in local.items()}
    added = 0
    for k, rows in base.items():
        if k not in out:
            out[k] = list(rows)
            added += len(rows)
            continue
        seen = {str(r.get("page_id") or "") for r in out[k] if isinstance(r, dict)}
        for r in rows:
            if not isinstance(r, dict):
                continue
            pid = str(r.get("page_id") or "")
            if pid and pid not in seen:
                out[k].append(r)
                seen.add(pid)
                added += 1
    try:
        keys = sorted(out, key=int)
    except (TypeError, ValueError):
        keys = sorted(out)
    dropped = 0
    for k in keys[:-keep]:
        out.pop(k, None)
        dropped += 1
    return out, added, dropped


def apply_spec(spec, ref, dry_run=False):
    """合并并写回一份文件；返回 (added, dropped, changed)。"""
    path = _path(spec["file"])
    local = load_path(path)
    base = load_ref(ref, spec["file"])
    if not base and not local:
        print("merge_history: %s 本地和远端都没有，跳过" % spec["file"])
        return 0, 0, False
    if spec["kind"] == "rounds":
        merged, added, dropped = merge_rounds(base, local)
    else:
        live = live_ids(_path(spec["topics"]), spec["id_field"])
        merged, added, dropped = merge(base, local, live)
    changed = merged != local
    if changed and not dry_run:
        save_path(path, merged)
    print("merge_history: %-24s 并入 %4d 条%s%s%s"
          % (spec["file"], added,
             "；清掉 %d 个已删主题键" % dropped if dropped else "",
             "；本地缺失，已从远端补回" if not local and base else "",
             "；内容无变化" if not changed else ("（dry-run 未写）" if dry_run else "")))
    return added, dropped, changed


def main():
    ap = argparse.ArgumentParser(description="数据文件防覆盖并集合并")
    ap.add_argument("ref", nargs="?", default="origin/main",
                    help="对照的 git 引用（默认 origin/main）")
    ap.add_argument("--dry-run", action="store_true", help="只打印，不写文件")
    ap.add_argument("--only", default="",
                    help="只合并某一份：douyin / xhs / xhs_discuss")
    a = ap.parse_args()
    specs = [s for s in SPECS if not a.only or s["name"] == a.only]
    if not specs:
        raise SystemExit("没有叫 %s 的数据文件；可选：%s"
                         % (a.only, "、".join(s["name"] for s in SPECS)))
    for spec in specs:
        apply_spec(spec, a.ref, dry_run=a.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
