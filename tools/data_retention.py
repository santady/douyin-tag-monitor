#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""15 天滚动数据 + 全量归档。

数据仓库里的 `data/*.gz` 只保留最近 15 天，给 PWA/Gitee Go 快速读取；
`archive/*_full.json.gz` 保留全量历史，给长期查询用。

用法（monitor.yml 里各跑一次）：
    python tools/data_retention.py seed --root . --archive-dir archive
    python tools/data_retention.py merge --root . --archive-dir archive --trim-current
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import time
from pathlib import Path

SPECS = (
    ("history.json.gz", "history_full.json.gz", "snapshots"),
    ("xhs_history.json.gz", "xhs_history_full.json.gz", "snapshots"),
    ("xhs_topic_discuss.json.gz", "xhs_topic_discuss_full.json.gz", "rounds"),
)
DAY = 86400
DEFAULT_DAYS = 15


def _load(path: Path):
    if not path.exists():
        return {}
    raw = path.read_bytes()
    if path.suffix == ".gz":
        raw = gzip.decompress(raw)
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("%s 顶层不是对象" % path)
    return data


def _dump(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as fh:
            fh.write(payload)
    os.replace(tmp, path)


def _ts(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def merge_snapshots(full: dict, current: dict) -> dict:
    """按主题键 + 时间戳并集；同一时间戳以 current 为准。"""
    merged = {}
    for key, entries in list(full.items()) + list(current.items()):
        if not isinstance(entries, list):
            continue
        bucket = merged.setdefault(str(key), {})
        for entry in entries:
            if isinstance(entry, (list, tuple)) and entry:
                bucket[_ts(entry[0])] = list(entry)
    return {key: [bucket[ts] for ts in sorted(bucket)] for key, bucket in merged.items()}


def trim_snapshots(data: dict, cutoff: float) -> dict:
    out = {}
    for key, entries in data.items():
        if not isinstance(entries, list):
            continue
        kept = [e for e in entries if isinstance(e, (list, tuple)) and e and _ts(e[0]) >= cutoff]
        if kept:
            out[str(key)] = kept
    return out


def merge_rounds(full: dict, current: dict) -> dict:
    """轮次键 → 记录数组；同轮同 page_id 以 current 为准。"""
    merged = {}
    for key, records in list(full.items()) + list(current.items()):
        if not isinstance(records, list):
            continue
        bucket = merged.setdefault(str(key), {})
        for record in records:
            if not isinstance(record, dict):
                continue
            identity = str(record.get("page_id") or record.get("name") or "")
            bucket[identity] = record
    out = {}
    for key in sorted(merged, key=lambda x: int(x) if x.isdigit() else x):
        out[key] = list(merged[key].values())
    return out


def trim_rounds(data: dict, cutoff: float) -> dict:
    return {str(k): v for k, v in data.items()
            if isinstance(v, list) and _ts(k) >= cutoff}


def seed(root: Path, archive_dir: Path):
    """首次迁移：把当前数据整份写入全量归档，不裁当前文件。"""
    for current_name, full_name, _kind in SPECS:
        current = root / current_name
        full = archive_dir / full_name
        if current.exists() and not full.exists():
            _dump(full, _load(current))
            print("seed %s -> %s" % (current_name, full))
        else:
            print("skip seed %s（当前或归档已存在）" % current_name)


def merge(root: Path, archive_dir: Path, days: int = DEFAULT_DAYS, trim_current: bool = False):
    cutoff = time.time() - days * DAY
    for current_name, full_name, kind in SPECS:
        current = root / current_name
        full = archive_dir / full_name
        current_data = _load(current)
        full_data = _load(full)
        if kind == "snapshots":
            merged = merge_snapshots(full_data, current_data)
            if trim_current:
                current_data = trim_snapshots(current_data, cutoff)
        else:
            merged = merge_rounds(full_data, current_data)
            if trim_current:
                current_data = trim_rounds(current_data, cutoff)
        _dump(full, merged)
        _dump(current, current_data)
        print("merge %s（%d 键）-> %s" % (current_name, len(merged), full))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("seed", "merge"))
    parser.add_argument("--root", default=".")
    parser.add_argument("--archive-dir", default="archive")
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS)
    parser.add_argument("--trim-current", action="store_true")
    args = parser.parse_args()
    root = Path(args.root)
    archive_dir = Path(args.archive_dir)
    if args.action == "seed":
        seed(root, archive_dir)
    else:
        merge(root, archive_dir, args.days, args.trim_current)


if __name__ == "__main__":
    main()
