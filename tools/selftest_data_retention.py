#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""data_retention 的离线自检：只标准库、临时目录，不碰生产数据。"""
import gzip
import json
import tempfile
import time
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import data_retention as d


def dump(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.GzipFile(filename=str(path), mode="wb", mtime=0) as fh:
        fh.write(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def load(path: Path):
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return json.load(fh)


class RetentionTest(unittest.TestCase):
    def test_merge_snapshots_keeps_union_and_current_wins(self):
        full = {"a": [[1, 10], [2, 20]], "b": [[1, 30]]}
        current = {"a": [[2, 99], [3, 40]]}
        out = d.merge_snapshots(full, current)
        self.assertEqual(out["a"], [[1, 10], [2, 99], [3, 40]])
        self.assertEqual(out["b"], [[1, 30]])

    def test_trim_snapshots_drops_old_and_empty(self):
        now = time.time()
        data = {"a": [[now - 20 * d.DAY, 1], [now - 1, 2]], "b": [[now - 30 * d.DAY, 3]]}
        out = d.trim_snapshots(data, now - 15 * d.DAY)
        self.assertEqual(list(out), ["a"])
        self.assertEqual(out["a"], [[now - 1, 2]])

    def test_merge_rounds_current_wins_and_sorted(self):
        full = {"100": [{"page_id": "a", "discuss": 1}, {"page_id": "b", "discuss": 2}],
                "99": [{"page_id": "c", "discuss": 3}]}
        current = {"100": [{"page_id": "a", "discuss": 9}, {"page_id": "d", "discuss": 4}]}
        out = d.merge_rounds(full, current)
        self.assertEqual(list(out), ["99", "100"])
        self.assertEqual([r["page_id"] for r in out["100"]], ["a", "b", "d"])
        self.assertEqual(out["100"][0]["discuss"], 9)

    def test_seed_then_merge_trim(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as td:
            root, archive = Path(td), Path(td) / "archive"
            dump(root / "history.json.gz", {
                "a": [[now - 20 * d.DAY, 1], [now - 2 * d.DAY, 2]],
            })
            dump(root / "xhs_history.json.gz", {
                "p": [[now - 20 * d.DAY, 5, 6], [now - 2 * d.DAY, 7, 8]],
            })
            dump(root / "xhs_topic_discuss.json.gz", {
                str(int(now - 20 * d.DAY)): [{"page_id": "p", "discuss": 1}],
                str(int(now - 2 * d.DAY)): [{"page_id": "p", "discuss": 2}],
            })
            d.seed(root, archive)
            self.assertTrue((archive / "history_full.json.gz").exists())
            self.assertEqual(len(load(archive / "history_full.json.gz")["a"]), 2)
            # 新增一条后合并；当前只留 15 天
            dump(root / "history.json.gz", {"a": [[now - 1 * d.DAY, 3]]})
            d.merge(root, archive, trim_current=True)
            full = load(archive / "history_full.json.gz")
            self.assertEqual(len(full["a"]), 3)
            self.assertEqual(len(load(root / "history.json.gz")["a"]), 1)
            self.assertEqual(len(load(root / "xhs_history.json.gz")["p"]), 1)
            self.assertEqual(len(load(root / "xhs_topic_discuss.json.gz")), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
