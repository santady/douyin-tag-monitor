#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从代码仓库历史恢复全量数据归档（一次性迁移用）。

用法：
    python tools/recover_full_history.py --root . --archive-dir archive

只读 git 历史，不修改工作区数据；把历史上所有版本的三个 gz 文件并集写入
archive/*_full.json.gz。迁移完成后代码仓库可以清历史，归档留在数据仓库。
"""
from __future__ import annotations

import argparse
import gzip
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import data_retention as d


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "core.quotePath=false", *args], capture_output=True, text=True, encoding="utf-8", errors="ignore")


def load_blob(commit: str, path: str):
    proc = subprocess.run(["git", "show", "%s:%s" % (commit, path)], capture_output=True)
    if proc.returncode != 0 or not proc.stdout:
        return {}
    try:
        raw = gzip.decompress(proc.stdout)
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 - 旧坏版本跳过，不阻塞全量合并
        return {}


def recover_assets(root: Path):
    """从历史恢复最新一版分类图/周报帖图，避免迁移后数据仓库缺图。"""
    listing = git("log", "--all", "--name-only", "--pretty=format:", "--",
                  "combined_*.png", "week_*.png").stdout
    names = sorted({line.strip() for line in listing.splitlines()
                    if line.strip().endswith(".png")})
    for name in names:
        commits = [line.strip() for line in git("log", "--all", "--format=%H", "--", name).stdout.splitlines()
                   if line.strip()]
        if not commits:
            continue
        proc = subprocess.run(["git", "show", "%s:%s" % (commits[0], name)], capture_output=True)
        if proc.returncode == 0 and proc.stdout:
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(proc.stdout)
            print("asset %s -> %s" % (name, target))


def recover(root: Path, archive_dir: Path):
    for current_name, full_name, kind in d.SPECS:
        full = d._load(archive_dir / full_name)
        commits = [line.strip() for line in git("log", "--all", "--format=%H", "--", current_name).stdout.splitlines()
                   if line.strip()]
        print("%s：扫描 %d 个历史版本" % (current_name, len(commits)))
        for index, commit in enumerate(commits, 1):
            blob = load_blob(commit, current_name)
            if not blob:
                continue
            if kind == "snapshots":
                full = d.merge_snapshots(full, blob)
            else:
                full = d.merge_rounds(full, blob)
            if index % 50 == 0:
                print("  %d/%d" % (index, len(commits)))
        current = root / current_name
        if current.exists():
            blob = d._load(current)
            if kind == "snapshots":
                full = d.merge_snapshots(full, blob)
            else:
                full = d.merge_rounds(full, blob)
        d._dump(archive_dir / full_name, full)
        print("%s -> %s（%d 键）" % (current_name, full_name, len(full)))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=".")
    parser.add_argument("--archive-dir", default="archive")
    parser.add_argument("--assets", action="store_true")
    args = parser.parse_args()
    recover(Path(args.root), Path(args.archive_dir))
    if args.assets:
        recover_assets(Path(args.root))


if __name__ == "__main__":
    main()
