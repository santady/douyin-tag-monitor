#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""首周存档自检：只用合成快照、临时档案和临时 PNG，不接触生产数据。"""
import copy
import datetime as dt
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import chart_week as cw
from selftest_chart_week import snaps_between

DATETIME = dt.datetime
FIRST = dt.date(2026, 11, 8)
TOPICS = [{"name": "测试主题", "ch_id": "test", "category": "测试"},
          {"name": "另一主题", "ch_id": "other", "category": "测试"}]


class Clock(DATETIME):
    day = FIRST

    @classmethod
    def now(cls, tz=None):
        return cls.combine(cls.day, dt.time(12), tzinfo=tz)


def history(first=FIRST, days=7, hour=2):
    return snaps_between(first - dt.timedelta(days=2), DATETIME.combine(
        first + dt.timedelta(days=days), dt.time(hour, 1), tzinfo=cw.dy.CST))


class WeekArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "preview"
        self.out.mkdir()
        self.archive = self.out / "week_archive.json"
        self.production = self.root / "production"
        self.production.mkdir()
        self.live = {"test": [], "other": []}
        for target, value in (("chart_week.ch._load_json", lambda _: TOPICS),
                              ("chart_week.dy.load_history", lambda: self.live),
                              ("chart_week.HERE", str(self.production)),
                              ("chart_week._dt.datetime", Clock)):
            p = patch(target, value)
            p.start()
            self.addCleanup(p.stop)
        Clock.day = FIRST

    def record(self, first=FIRST, name="测试主题"):
        return cw.build_record_chart(name, first_day=first.strftime("%m-%d"),
                                     out_dir=str(self.out))

    def layers(self, first=FIRST):
        return cw.build_week_layers("测试主题", first_day=first.strftime("%m-%d"),
                                    now=Clock.day, archive_path=str(self.archive))

    def saved(self):
        return json.loads(self.archive.read_text(encoding="utf-8"))

    def test_gather_default_and_explicit_snapshots(self):
        snaps = history(days=0, hour=6)
        self.live["test"] = snaps
        expected = cw.gather("测试主题", from_date=FIRST)
        with patch.object(cw.dy, "load_history", side_effect=AssertionError("不应重读 live")):
            self.assertEqual(cw.gather("测试主题", from_date=FIRST, snaps=snaps), expected)
            with self.assertRaises(SystemExit):
                cw.gather("测试主题", from_date=FIRST, snaps=[])

    def test_layers_are_read_only_and_anchor_uses_live(self):
        self.live["test"] = history(days=0, hour=6)
        Clock.day = dt.date(2030, 1, 1)
        self.layers()
        self.assertFalse(self.archive.exists())
        self.assertEqual(list(self.production.iterdir()), [])
        self.record()
        self.assertEqual(self.saved()["test"]["first_date"], "2026-11-08")
        original = self.archive.read_bytes()
        stamp = self.archive.stat().st_mtime_ns
        self.layers()
        self.assertEqual(self.archive.read_bytes(), original)
        self.assertEqual(self.archive.stat().st_mtime_ns, stamp)

    def test_prune_30_days_preserves_full_chart_and_bounded_archive(self):
        self.live["test"] = history()
        Clock.day = FIRST + dt.timedelta(days=7)
        self.record()
        saved = self.saved()["test"]
        self.assertEqual(saved["days"], 7)
        self.assertEqual(len(saved["snaps"]), 97)
        self.assertEqual(saved["snaps"], cw._week_snaps(self.live["test"], FIRST, 7))
        original = self.archive.read_bytes()
        stamp = self.archive.stat().st_mtime_ns

        Clock.day = FIRST + dt.timedelta(days=60)
        self.live["test"] = history(days=60, hour=6)
        before = self.layers()
        self.record()                                    # 裁剪前的一轮（层数更多）
        now = DATETIME.combine(Clock.day, dt.time(6, 1), tzinfo=cw.dy.CST).timestamp()
        cw.dy.prune_history(self.live, TOPICS, now)
        self.assertTrue(self.live["test"])
        self.assertGreater(min(s[0] for s in self.live["test"]), saved["snaps"][-1][0])
        # 2026-11-14 逐周叠加：裁剪后首周由归档保全、当前周仍在保留期内，
        # 超出保留期的中间周随数据消失（层数变少），但已出现的层不再变化。
        after = self.layers()
        self.assertEqual(after[0], before[0])
        self.assertEqual(after[-1], before[-1])
        self.assertLess(len(after), len(before))
        self.assertTrue(all(l["meta"]["days"][0] != "11-15" for l in after),
                        "超出保留期的第 2 周应已消失")
        # 裁剪后的 record 必须**幂等**：再跑一轮产出逐字节相同的图、归档不再重写。
        with patch.object(cw.os, "replace", wraps=os.replace) as replace:
            path, after_grid, after_meta = self.record()
            replace.assert_not_called()
        png = Path(path).read_bytes()
        self.assertEqual((after_grid, after_meta), cw.gather(
            "测试主题", from_date=FIRST + dt.timedelta(days=56), snaps=self.live["test"]))
        with patch.object(cw.os, "replace", wraps=os.replace) as replace:
            path2, grid2, meta2 = self.record()
            replace.assert_not_called()
        self.assertEqual((grid2, meta2), (after_grid, after_meta))
        self.assertEqual(Path(path2).read_bytes(), png)
        self.assertEqual(self.archive.read_bytes(), original)
        self.assertEqual(self.archive.stat().st_mtime_ns, stamp)
        current_first = FIRST + dt.timedelta(days=56)
        self.assertEqual((after_grid, after_meta), cw.gather(
            "测试主题", from_date=current_first, snaps=self.live["test"]))

    def test_cross_month_and_year_survive_pruning(self):
        for first in (dt.date(2026, 11, 28), dt.date(2026, 12, 28)):
            with self.subTest(first=first):
                if self.archive.exists():
                    self.archive.unlink()
                Clock.day = first + dt.timedelta(days=7)
                self.live["test"] = history(first)
                before = self.layers(first)[0]
                self.record(first)
                self.assertEqual(self.saved()["test"]["first_date"], first.isoformat())
                self.assertEqual(before["meta"]["days"], [
                    (first + dt.timedelta(days=i)).strftime("%m-%d") for i in range(7)])
                Clock.day = first + dt.timedelta(days=60)
                self.live["test"] = history(first, days=60)
                cw.dy.prune_history(self.live, TOPICS, DATETIME.combine(
                    Clock.day, dt.time(2, 1), tzinfo=cw.dy.CST).timestamp())
                self.assertEqual(self.layers(first)[0], before)
                self.record(first)
                self.assertEqual(self.saved()["test"]["first_date"], first.isoformat())

    def test_next_year_same_month_day_does_not_reanchor_or_mix(self):
        Clock.day = FIRST + dt.timedelta(days=7)
        old = history()
        self.live["test"] = old
        first_layer = self.layers()[0]
        self.record()
        original = self.archive.read_bytes()
        next_year = FIRST.replace(year=2027)
        Clock.day = next_year + dt.timedelta(days=7)
        self.live["test"] = [[s[0], s[1] * 7, *s[2:]] for s in history(next_year)]
        layers = self.layers()
        self.assertEqual(layers[0], first_layer)
        # 2026-11-14 逐周叠加：一年后首周层原样保留（来自归档）；当前周以
        # 绝对周数标注（首周起第 54 周）。中间数据空洞的周不出现。
        self.assertIn("第 54 周", layers[-1]["label"])
        self.record()
        self.assertEqual(self.archive.read_bytes(), original)
        self.assertEqual(cw.gather("测试主题", from_date=FIRST, snaps=old + self.live["test"]),
                         cw.gather("测试主题", from_date=FIRST, snaps=old))
        with self.assertRaises(SystemExit):
            cw.gather("测试主题", from_date=FIRST, snaps=self.live["test"])

    def test_midnight_endpoint_and_existing_drift_tolerance(self):
        for minute, has_last_slot in ((1, True), (28, True), (29, False)):
            with self.subTest(minute=minute):
                if self.archive.exists():
                    self.archive.unlink()
                Clock.day = FIRST + dt.timedelta(days=7)
                snaps = history(hour=0)
                snaps[-1][0] += (minute - 1) * 60
                self.live["test"] = snaps
                before = self.layers()[0]
                self.assertEqual(22 in before["grid"]["11-14"], has_last_slot)
                self.record()
                self.assertEqual(self.saved()["test"]["snaps"][-1], snaps[-1])
                self.live["test"] = []
                self.assertEqual(self.layers()[0], before)

    def test_previous_day_comparison_and_raw_missing_points_survive(self):
        self.live["test"] = history(days=0, hour=12)
        first_four = DATETIME.combine(FIRST, dt.time(4, 1), tzinfo=cw.dy.CST).timestamp()
        self.live["test"] = [s for s in self.live["test"] if s[0] != first_four]
        missing = next(s for s in self.live["test"] if s[0] == first_four + 4 * 3600)
        missing[1] = None
        missing.append({"source": "raw", "value": None})
        before = self.layers()[0]
        self.assertEqual(before["meta"]["prev_day"], "11-07")
        self.assertEqual(len(before["meta"]["prev_slots"]), 12)
        self.assertEqual(set(before["grid"]["11-08"]), {0, 10})
        self.record()
        self.assertIn(missing, self.saved()["test"]["snaps"])
        self.live["test"] = []
        self.assertEqual(self.layers()[0], before)
        self.record()

    def test_live_same_timestamp_correction_wins_and_is_saved_once(self):
        Clock.day = FIRST + dt.timedelta(days=7)
        self.live["test"] = history(hour=0)
        self.record()
        original = self.saved()["test"]
        corrected = copy.deepcopy(self.live["test"][-1])
        corrected[1] += 12345
        corrected[2:] = [None, 1, {"corrected": True}]
        self.live["test"] = [corrected]
        self.assertEqual(self.layers()[0]["grid"]["11-14"][22], 5_012_345)
        with patch.object(cw.os, "replace", wraps=os.replace) as replace:
            self.record()
            replace.assert_called_once()
        saved = self.saved()["test"]
        self.assertEqual(len(saved["snaps"]), len(original["snaps"]))
        self.assertEqual(saved["snaps"][-1], corrected)
        self.live["test"] = []
        self.assertEqual(self.layers()[0]["grid"]["11-14"][22], 5_012_345)

    def test_corrupt_archive_is_reported_not_overwritten(self):
        self.live["test"] = history(days=0)
        valid = {"first_date": "2026-11-08", "days": 7, "snaps": [[123, None]]}
        bad_entries = [dict(valid, first_date="11-08"), dict(valid, first_date="20261108"),
                       dict(valid, days="7"), dict(valid, days=True),
                       dict(valid, snaps=[["123", 4]]), dict(valid, snaps=[[123, "4"]]),
                       dict(valid, snaps=[[123, float("nan")]]), {"days": 7}]
        bad_files = [b"{", b"", b"\xff", b"null", b"[]"] + [
            json.dumps({"test": entry}).encode("utf-8") for entry in bad_entries]
        for raw in bad_files:
            with self.subTest(raw=raw):
                self.archive.write_bytes(raw)
                with patch.object(cw, "render") as render, patch.object(cw, "render_week_stack") as two:
                    with self.assertRaisesRegex(ValueError, "首周档案.*损坏"):
                        self.record()
                    render.assert_not_called()
                    two.assert_not_called()
                self.assertEqual(self.archive.read_bytes(), raw)

    def test_render_failure_does_not_create_or_update_archive(self):
        for days in (0, 7):
            self.live["test"] = history(days=days)
            Clock.day = FIRST + dt.timedelta(days=days)
            for existing in (False, True):
                with self.subTest(days=days, existing=existing):
                    if self.archive.exists():
                        self.archive.unlink()
                    if existing:
                        self.record()
                    original = self.archive.read_bytes() if existing else None
                    self.live["test"][-1][1] += 10
                    with patch.object(cw, "render", side_effect=RuntimeError("render failed")), \
                            patch.object(cw, "render_week_stack", side_effect=RuntimeError("render failed")):
                        with self.assertRaisesRegex(RuntimeError, "render failed"):
                            self.record()
                    self.assertEqual(self.archive.read_bytes() if self.archive.exists() else None, original)

    def test_archive_corrupted_during_render_is_not_overwritten(self):
        self.live["test"] = history(days=0)
        self.record()
        render = cw.render

        def corrupt_after_render(*args):
            path = render(*args)
            self.archive.write_bytes(b"broken during render")
            return path

        with patch.object(cw, "render", side_effect=corrupt_after_render):
            with self.assertRaisesRegex(ValueError, "首周档案.*损坏"):
                self.record()
        self.assertEqual(self.archive.read_bytes(), b"broken during render")

    def test_atomic_replace_failure_keeps_archive_and_cleans_temp(self):
        self.live["test"] = history(days=0)
        self.record()
        original = self.archive.read_bytes()
        self.live["test"][-1][1] += 10
        with patch.object(cw.os, "replace", side_effect=OSError("replace failed")):
            with self.assertRaisesRegex(OSError, "replace failed"):
                self.record()
        self.assertEqual(self.archive.read_bytes(), original)
        self.assertEqual(list(self.out.glob("*.tmp")), [])

    def test_preview_uses_only_its_output_archive(self):
        formal = self.production / "week_archive.json"
        formal.write_bytes(b"production must not be read or changed")
        self.live["test"] = history(days=0)
        path, _, _ = self.record()
        self.assertEqual(Path(path).parent, self.out)
        self.assertTrue(self.archive.is_file())
        self.assertEqual(formal.read_bytes(), b"production must not be read or changed")
        with self.assertRaisesRegex(ValueError, "首周档案.*损坏"):
            cw.build_week_layers("测试主题", now=Clock.day)

    def test_other_topics_and_changes_during_render_are_preserved(self):
        self.live["test"] = history(days=0)
        self.live["other"] = history(days=0, hour=4)
        self.record(name="另一主题")
        other = self.saved()["other"]
        self.record()
        self.assertEqual(self.saved()["other"], other)
        first = self.saved()["test"]
        self.record(name="另一主题")
        self.assertEqual(self.saved()["test"], first)
        render = cw.render
        during = copy.deepcopy(other)
        during["snaps"][-1][1] += 33

        def update_other_after_render(*args):
            path = render(*args)
            saved = self.saved()
            saved["other"] = during
            self.archive.write_text(json.dumps(saved), encoding="utf-8")
            return path

        self.live["test"][-1][1] += 10
        with patch.object(cw, "render", side_effect=update_other_after_render):
            self.record()
        self.assertEqual(self.saved()["other"], during)
        self.assertNotEqual(self.saved()["test"], first)

    def test_days_change_is_rejected_without_overwrite(self):
        self.live["test"] = history(days=0)
        self.record()
        original = self.archive.read_bytes()
        with self.assertRaisesRegex(ValueError, "首周档案已固定"):
            cw.build_record_chart("测试主题", days=8, out_dir=str(self.out))
        self.assertEqual(self.archive.read_bytes(), original)

    def test_pruned_history_cannot_invent_an_unseeded_first_week(self):
        Clock.day = FIRST + dt.timedelta(days=60)
        self.live["test"] = history(days=60)
        cw.dy.prune_history(self.live, TOPICS, DATETIME.combine(
            Clock.day, dt.time(2, 1), tzinfo=cw.dy.CST).timestamp())
        with self.assertRaises(SystemExit):
            self.record()
        self.assertFalse(self.archive.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
