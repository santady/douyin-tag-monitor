#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把公开数据仓库（PWA mirror）同步到本地代码仓库根目录。

代码仓库 2026-11-27 起不再跟踪数据文件；本地跑 server.py / monitor.py 前先执行：
    python tools/sync_data.py
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

DATA_FILES = (
    "topics.json", "xhs_topics.json", "history.json.gz", "xhs_history.json.gz",
    "xhs_topic_discuss.json.gz", "report.md", "xhs_report.md", "alert_state.json",
    "xhs_discuss_status.json", "week_archive.json", "douban_posts.json",
)
IMAGE_GLOBS = ("combined_*.png", "week_*.png")
REPO = "https://github.com/santady/pulse-atlas-data.git"


def sync(root: Path, repo: str = REPO, branch: str = "mirror",
         git_exe: str = "git", exclude: tuple = ()):
    """把数据仓库的文件复制到 root；exclude 里的文件名一律不覆盖。

    主题名单（topics.json / xhs_topics.json）归代码仓库管：控制台增删主题直接
    提交代码仓库，数据仓库那份要等下一轮云端回写才追上，所以下面用
    exclude=("topics.json", "xhs_topics.json") 让 git_pull() 不覆盖刚改过的名单。
    """
    root = Path(root)
    with tempfile.TemporaryDirectory(prefix="tag-monitor-data-") as td:
        tmp = Path(td) / "repo"
        subprocess.run([git_exe, "clone", "--quiet", "--depth", "1", "--branch", branch, repo, str(tmp)],
                       check=True)
        data = tmp / "data"
        for name in DATA_FILES:
            if name in exclude:
                continue
            src = data / name
            if src.exists():
                shutil.copy2(src, root / name)
        for pattern in IMAGE_GLOBS:
            for src in data.glob(pattern):
                shutil.copy2(src, root / src.name)
        archive = tmp / "archive"
        if archive.is_dir():
            (root / "archive").mkdir(exist_ok=True)
            for src in archive.glob("*"):
                if src.is_file():
                    shutil.copy2(src, root / "archive" / src.name)
    print("数据已同步到 %s（%s/%s）" % (root, repo, branch))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=".")
    parser.add_argument("--repo", default=REPO)
    parser.add_argument("--branch", default="mirror")
    args = parser.parse_args()
    sync(Path(args.root), args.repo, args.branch)


if __name__ == "__main__":
    main()
