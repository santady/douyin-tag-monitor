#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""可视化出图（chart_studio.py）回归自检。

依赖 Pillow；用 Python 3.13 运行：
    C:\\Users\\1vy\\AppData\\Local\\Programs\\Python\\Python313\\python.exe tools/selftest_chart_studio.py

覆盖：选项契约、对比图、分时图、颜色/标签/标题/尺寸/格式/保存路径、失败提示。
不访问网络，只用本机历史快照；历史为空时会在对应断言处明确失败。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PIL import Image, ImageDraw

import chart_studio


def test_options():
    opts = chart_studio.options()
    assert opts["ok"] is True
    assert [m["id"] for m in opts["modes"]] == ["category", "timeline", "curve"]
    assert opts["defaults"]["mode"] == "category", "默认应落在合并后的分类图上"
    assert "d1" in [m["id"] for m in opts["metrics"]]
    assert opts["topics"], "主题目录不能为空"
    assert opts["categories"], "分类清单不能为空（出图工作台的分类图要用）"
    names = [c["name"] for c in opts["categories"]]
    assert len(names) == len(set(names)), "分类名不应重复"
    assert all(c["count"] > 0 for c in opts["categories"]), "每个分类都应至少有一个主题"
    counts = [c["count"] for c in opts["categories"]]
    assert counts == sorted(counts, reverse=True), "分类应按主题数从多到少排"
    assert opts["dates"], "日期候选不能为空"
    # 分类图只补历史：候选里不能出现今天/未来（今天等于「最新」那张）
    import datetime as _dt
    from topic_math import CST as _CST
    today = _dt.datetime.now(_CST).strftime("%Y-%m-%d")
    cd = opts["category_dates"]
    assert isinstance(cd, list), cd
    assert all(_dt.datetime.strptime(d, "%Y-%m-%d") and d < today for d in cd), cd
    assert cd == sorted(cd, reverse=True), "历史日期应新的在前"
    assert opts["defaults"]["start_date"] and opts["defaults"]["end_date"], "默认应为日期区间"
    assert opts["counts"]["both"] > 0, "双平台主题不应为 0"


def test_category_render():
    """分类图：只画选中那一类，返回 PNG 预览与尺寸；未知分类要报错。"""
    import combine_charts
    cat = chart_studio.options()["categories"][0]["name"]
    tmp = tempfile.mkdtemp(prefix="dtp-cat-")
    path = os.path.join(tmp, "combined_%s.png" % cat)
    img = Image.new("RGB", (240, 120), (255, 255, 255))
    ImageDraw.Draw(img).rectangle([8, 8, 232, 112], outline=(37, 99, 235))
    img.save(path)

    old_build = combine_charts.build
    calls = []

    def fake_build(out_dir=None, only=None, names=None, at=None, hours=None,
                   start=None, end=None):
        calls.append({"only": only, "names": names, "at": at, "hours": hours,
                      "start": start, "end": end})
        return [path]

    combine_charts.build = fake_build
    try:
        r = chart_studio.generate_category({"cat": cat})
        assert calls[-1] == {"only": cat, "names": None, "at": None, "hours": None,
                             "start": None, "end": None}, calls[-1]
        assert r["ok"] is True and r["mode"] == "category"
        assert r["width"] == 240 and r["height"] == 120, r
        assert r["preview"].startswith("data:image/png;base64,"), r["preview"][:24]
        assert r["category"] == cat and r["path"] == path
        assert r["date"] == "", "最新口径不该带日期"
        assert r["window"]["mode"] == "live" and r["window"]["hours"] == 24.0, r["window"]
        assert "url" not in r, "仓库外的临时文件不应暴露成 /file/ URL"

        # 近 N 小时：hours 透传给 build(hours=...)
        r_h = chart_studio.generate_category({"cat": cat, "hours": 6})
        assert calls[-1]["hours"] == 6.0 and calls[-1]["at"] is None, calls[-1]
        assert r_h["window"] == {"mode": "hours", "hours": 6.0, "start": "",
                                 "end": "", "label": "6 小时"}, r_h["window"]
        assert "近 6 小时" in r_h["title"], r_h["title"]

        # 自定义起止：start/end 透传，标题带区间
        r_r = chart_studio.generate_category(
            {"cat": cat, "start": "2026-11-25 10:00", "end": "2026-11-27T15:00"})
        assert calls[-1]["start"] == "2026-11-25 10:00", calls[-1]
        assert calls[-1]["end"] == "2026-11-27 15:00", calls[-1]
        assert r_r["window"]["mode"] == "range" and r_r["window"]["hours"] == 53.0, r_r["window"]
        assert "2026-11-25 10:00" in r_r["title"], r_r["title"]

        # 补历史：date 透传给 build(at=...)，返回里带 date
        old_hist = chart_studio._history_dates
        chart_studio._history_dates = lambda days=60: ["2099-01-02", "2026-11-27"]
        # 2099 是未来（用来兜未来日期），真实可补的那天用 2026-11-27
        try:
            r2 = chart_studio.generate_category({"cat": cat, "date": "2026-11-27"})
            assert calls[-1]["at"] == "2026-11-27", calls[-1]
            assert r2["date"] == "2026-11-27" and r2["title"].endswith("2026-11-27"), r2
            for bad, hint in [("2099-01-02", "未来"), ("2026-11-20", "没有采集数据"),
                              ("2026/11/27", "YYYY-MM-DD")]:
                try:
                    chart_studio.generate_category({"cat": cat, "date": bad})
                except ValueError as e:
                    assert hint in str(e), (bad, e)
                else:
                    raise AssertionError("日期 %s 应当失败" % bad)

            # 时间范围的各种非法输入
            for payload, hint in [
                ({"hours": 0}, "1 小时到 30 天"),
                ({"hours": 1000}, "1 小时到 30 天"),
                ({"hours": "abc"}, "要是数字"),
                ({"start": "2026-11-25 10:00"}, "同时给开始和结束"),
                ({"start": "2026-11-27 15:00", "end": "2026-11-25 10:00"}, "晚于开始"),
                ({"start": "2026-11-27 15:00", "end": "2026-11-27 15:30"}, "至少 1 小时"),
                ({"start": "2026-10-20 00:00", "end": "2026-11-27 15:00"}, "最多 30 天"),
                ({"start": "2099-01-01 00:00", "end": "2099-01-02 00:00"}, "不能晚于现在"),
                ({"start": "2026/11/25 10:00", "end": "2026-11-27 15:00"}, "YYYY-MM-DD HH:MM"),
                ({"start": "2020-01-01 00:00", "end": "2020-01-02 00:00"}, "超出保留期"),
            ]:
                body = dict(payload, cat=cat)
                try:
                    chart_studio.generate_category(body)
                except ValueError as e:
                    assert hint in str(e), (payload, e)
                else:
                    raise AssertionError("时间范围 %s 应当失败" % payload)
        finally:
            chart_studio._history_dates = old_hist

        # 自选主题：走 names 分支，和分类图共用同一套窗口校验与合成器
        picked = [t["name"] for t in chart_studio.catalog()[:2]]
        r_n = chart_studio.generate_category({"topics": picked, "hours": 6})
        assert calls[-1]["only"] is None and calls[-1]["names"] == picked, calls[-1]
        assert calls[-1]["hours"] == 6.0, calls[-1]
        assert r_n["category"] == "自选" and r_n["topics"] == picked, r_n
        assert "自选" in r_n["title"] and "近 6 小时" in r_n["title"], r_n["title"]
        for body, hint in [({"topics": ["绝对不存在的主题"]}, "没有"),
                           ({"cat": "", "topics": []}, "请先选择分类")]:
            try:
                chart_studio.generate_category(body)
            except ValueError as e:
                assert hint in str(e), (body, e)
            else:
                raise AssertionError("自选参数 %s 应当失败" % body)

        try:
            chart_studio.generate_category({"cat": "不存在的分类"})
        except ValueError:
            pass
        else:
            raise AssertionError("未知分类应当失败")

        old_build_ret = combine_charts.build
        combine_charts.build = lambda *a, **k: []
        try:
            chart_studio.generate_category({"cat": cat})
        except ValueError as e:
            assert "暂无可出图的数据" in str(e), e
        else:
            raise AssertionError("没有可出图数据时应当失败")
        finally:
            combine_charts.build = old_build_ret
    finally:
        combine_charts.build = old_build


def test_compare_render():
    tmp = tempfile.mkdtemp(prefix="dtp-chart-")
    out = os.path.join(tmp, "compare.png")
    r = chart_studio.generate({
        "mode": "compare",
        "topics": ["杨超越", "白鹿", "赵露思"],
        "metric": "d1",
        "title": "回归 · 对比图",
        "width": 1200,
        "height": 0,
        "format": "png",
        "path": out,
        "colors": {"dy": "#123456", "xhs": "#654321"},
        "labels": {"dy": "DY", "xhs": "XHS"},
    })
    assert r["ok"] and r["path"] == os.path.abspath(out), r
    assert os.path.isfile(r["path"]) and r["bytes"] > 1000
    with Image.open(r["path"]) as im:
        assert im.size == (1200, r["height"]), im.size
        assert im.mode == "RGB"
    assert r["preview"].startswith("data:image/png;base64,")
    assert r["title"] == "回归 · 对比图"
    assert r["elapsed_ms"] < 60000


def test_timeline_render():
    opts = chart_studio.options()
    start = opts["defaults"]["start_date"]
    end = opts["defaults"]["end_date"]
    # 选一个有历史、且双平台都存在的主题；当前监控列表里优先用太阳雨。
    names = {t["name"] for t in opts["topics"]}
    topic = "今天是太阳雨" if "今天是太阳雨" in names else opts["topics"][0]["name"]
    tmp = tempfile.mkdtemp(prefix="dtp-chart-")
    out = os.path.join(tmp, "timeline.png")
    try:
        r = chart_studio.generate({
            "mode": "timeline", "topics": [topic],
            "start_date": start, "end_date": end,
            "step": 2, "metric": "d1", "width": 1000, "height": 760,
            "format": "png", "path": out, "title": "回归 · 分时图",
        })
    except ValueError as e:
        raise AssertionError("分时图失败：%s（range=%s..%s topic=%s）" % (e, start, end, topic))
    assert r["ok"], r
    assert r["path"] == os.path.abspath(out), r["path"]
    assert r["format"] == "png"
    with Image.open(r["path"]) as im:
        assert im.size == (1000, 760), im.size
        assert im.format == "PNG"
    assert r["preview"].startswith("data:image/png;base64,")
    # 2026-11-25 起出图只保留 PNG；旧的 jpg/webp 入口必须明确拒绝
    try:
        chart_studio.generate({
            "mode": "timeline", "topics": [topic],
            "start_date": start, "end_date": end,
            "format": "jpg", "path": os.path.join(tmp, "timeline.jpg"),
        })
        raise AssertionError("jpg 应该被拒绝")
    except ValueError as e:
        assert "只支持 png" in str(e), e


def test_curve_render():
    """曲线模式：单主题双平台、多主题叠加、单日、错误路径。"""
    opts = chart_studio.options()
    dates = opts["dates"]
    names = {t["name"] for t in opts["topics"]}
    topic = "今天是太阳雨" if "今天是太阳雨" in names else opts["topics"][0]["name"]
    tmp = tempfile.mkdtemp(prefix="dtp-chart-")
    # 单主题双平台：结束日期选最新数据日（dates[1]；dates[0] 是次日留白），开始往前 8 天
    r = chart_studio.generate({
        "mode": "curve", "topics": [topic],
        "start_date": dates[min(8, len(dates) - 1)], "end_date": dates[1],
        "width": 1600, "height": 0, "format": "png",
        "path": os.path.join(tmp, "curve.png"),
    })
    assert r["ok"], r
    assert os.path.isfile(r["path"]) and r["bytes"] > 1000, r
    with Image.open(r["path"]) as im:
        assert im.size[0] == 1600 and im.size[1] >= 520, im.size
    assert r["metric"] == "value" and r["metric_label"] == "累计总量"
    # 多主题：默认标题是多主题走势
    others = [t["name"] for t in opts["topics"] if t["name"] != topic][:2]
    r2 = chart_studio.generate({
        "mode": "curve", "topics": [topic] + others,
        "start_date": dates[min(8, len(dates) - 1)], "end_date": dates[1],
        "width": 1600, "path": os.path.join(tmp, "curve_multi.png"),
    })
    assert r2["ok"] and r2["title"] == "多主题走势", r2["title"]
    # 单日（≤2 天走 HH:MM 刻度分支）。刚过 0 点时 dates[1]=今天只有 1 个点，
    # 单日曲线至少要 2 个点 → 固定选一个完整日（倒数第二天）避免午夜误报。
    full_day = dates[min(2, len(dates) - 1)]
    r3 = chart_studio.generate({
        "mode": "curve", "topics": [topic],
        "start_date": full_day, "end_date": full_day,
        "width": 1200, "path": os.path.join(tmp, "curve_1d.png"),
    })
    assert r3["ok"], r3
    # 次日留白（dates[0] 无数据）应当明确报错而不是出空图
    try:
        chart_studio.generate({"mode": "curve", "topics": [topic],
                               "start_date": dates[0], "end_date": dates[0],
                               "path": os.path.join(tmp, "curve_empty.png")})
    except ValueError:
        pass
    else:
        raise AssertionError("无数据的次日应报错")


def test_curve_xhs_legend_has_no_dash():
    """note平台图例前不画虚线，只保留dsp平台的一条实线图例。"""
    t0, t1 = 1800000000, 1800086400
    data = {
        "series": [
            {"name": "测试", "pf": "dy", "ci": 0, "pts": [(t0, 10), (t1, 20)]},
            {"name": "测试", "pf": "xhs", "ci": 0, "pts": [(t0, 30), (t1, 40)]},
        ],
        "t0": t0, "t1": t1, "metric_label": "累计总量",
        "date_range": "2026-11-20 - 2026-11-21",
    }
    opts = chart_studio.normalize_options({
        "mode": "curve", "topics": ["测试"],
        "start_date": "2026-11-20", "end_date": "2026-11-21", "width": 1600,
    })
    calls = []
    real_draw = ImageDraw.Draw

    class RecordingDraw:
        def __init__(self, image):
            self.draw = real_draw(image)

        def __getattr__(self, name):
            return getattr(self.draw, name)

        def line(self, xy, **kwargs):
            calls.append((list(xy), kwargs))
            return self.draw.line(xy, **kwargs)

    ImageDraw.Draw = RecordingDraw
    try:
        chart_studio.render_curve(data, opts)
    finally:
        ImageDraw.Draw = real_draw

    legend_y = 286 + 22
    legend_lines = []
    for xy, _ in calls:
        ys = [xy[1], xy[3]] if xy and isinstance(xy[0], (int, float)) else [p[1] for p in xy]
        if ys and all(abs(float(y) - legend_y) < 0.01 for y in ys):
            legend_lines.append(xy)
    assert len(legend_lines) == 1, "图例只应保留dsp平台实线，note平台前不应有虚线：%r" % legend_lines


def test_curve_limits():
    """曲线的主题数上限与区间上限在 normalize_options 里拦截。"""
    payload = {"mode": "curve", "topics": ["t%d" % i for i in range(9)],
               "start_date": "2026-11-01", "end_date": "2026-11-02"}
    try:
        chart_studio.normalize_options(payload)
    except ValueError:
        pass
    else:
        raise AssertionError("9 个主题应超上限")
    payload = {"mode": "curve", "topics": ["太阳雨"],
               "start_date": "2026-06-01", "end_date": "2026-11-14"}
    try:
        chart_studio.normalize_options(payload)
    except ValueError:
        pass
    else:
        raise AssertionError("167 天应超 92 天上限")


def test_week_format_has_no_commas():
    """2026-11-15 用户定：正数不带加号，34382371 → 3438（单位万在图头）。"""
    import chart_week
    assert chart_week._fmt_week(34382371) == "3438"
    assert chart_week._fmt_week(-15275076) == "-1528"
    assert chart_week._fmt_week(None) == "—"


def test_errors():
    for payload in (
        {"mode": "compare", "topics": []},
        {"mode": "timeline", "topics": ["杨超越", "白鹿"], "date": "2026-11-13"},
        {"mode": "timeline", "topics": ["杨超越"],
         "start_date": "2026-11-14", "end_date": "2026-11-13"},
        {"mode": "timeline", "topics": ["杨超越"],
         "start_date": "2026-10-20", "end_date": "2026-11-13"},
    ):
        try:
            chart_studio.normalize_options(payload)
        except ValueError:
            pass
        else:
            raise AssertionError("应当拒绝：%r" % (payload,))
    try:
        chart_studio.generate({"mode": "timeline", "topics": ["不存在的测试主题"],
                               "date": "2026-11-13", "path": os.path.join(tempfile.mkdtemp(), "x.png")})
    except ValueError:
        pass
    else:
        raise AssertionError("不存在的分时主题应当失败")


def main():
    tests = [test_options, test_category_render, test_compare_render, test_timeline_render,
             test_curve_render, test_curve_xhs_legend_has_no_dash, test_curve_limits,
             test_week_format_has_no_commas, test_errors]
    failed = 0
    for fn in tests:
        try:
            fn()
            print("PASS  " + fn.__name__)
        except Exception as e:
            failed += 1
            print("FAIL  " + fn.__name__ + ": " + repr(e))
    if failed:
        raise SystemExit(1)
    print("OK  %d 项出图自检通过" % len(tests))


if __name__ == "__main__":
    main()
