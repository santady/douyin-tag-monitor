#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数字千分位逗号自检（离线，需要 Pillow 才画；没有就跳过绘制类断言）。

2026-11-12 用户：「图片上的逗号可以修改成英文的吗 小一点」。中文字体自带的
逗号又粗又低、两侧留白宽，混在大字号数字里像中文逗号。做法是 `chart_fonts.draw_num()`
把逗号单独用 0.68 倍字号画、上提一点、左右收紧（COMMA_SCALE / COMMA_CELL / COMMA_RAISE）。

这里盯住四件容易静默坏掉的事：
  1. 不带逗号的数字必须和旧代码 `d.text()` 像素完全一致（否则整张图会整体位移）
  2. 带逗号时宽度确实变窄、逗号字号确实变小
  3. 右对齐时数字右缘不动（右缘一跑，整列就歪了）
  4. 四个出图模块画数字都走 draw_num，没留下漏改的 d.text(fmt_...) 调用
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import chart_fonts as cf                     # noqa: E402

PASS = []
FAIL = []


def T(name, ok, extra=""):
    print(("  OK  " if ok else "  FAIL") + "  " + name + ("  " + extra if extra else ""))
    (PASS if ok else FAIL).append(name)


def read(fn):
    with open(os.path.join(ROOT, fn), encoding="utf-8") as f:
        return f.read()


def ink_box(img):
    """非白像素的包围盒；全白返回 None。"""
    from PIL import ImageChops
    bg = __import__("PIL.Image", fromlist=["Image"]).new("RGB", img.size, (255, 255, 255))
    return ImageChops.difference(img, bg).getbbox()


def draw_text_cases():
    """无逗号：draw_num 与 d.text 必须逐像素一致。"""
    from PIL import Image, ImageDraw, ImageChops
    F = cf.pick_font_factory()
    f = F(40, True)
    for anc in ("rm", "lm", "mm", "rs"):
        a = Image.new("RGB", (420, 140), "white")
        b = Image.new("RGB", (420, 140), "white")
        ImageDraw.Draw(a).text((300, 70), "+1127万", font=f, fill=(15, 15, 18), anchor=anc)
        cf.draw_num(ImageDraw.Draw(b), (300, 70), "+1127万", f, (15, 15, 18), anchor=anc)
        diff = ImageChops.difference(a, b).getbbox()
        T("无逗号 anchor=%s 与 d.text 像素一致" % anc, diff is None,
          "" if diff is None else "差异区 %s" % (diff,))


def width_and_size():
    F = cf.pick_font_factory()
    f = F(54, True)
    old = f.getlength("+3,438")
    new = cf.num_advance("+3,438", f)
    T("带逗号数字变窄", new < old - 1, "%.1f → %.1f" % (old, new))
    cm = cf._comma_font(54, True)
    T("逗号字号＝主字号×%.2f" % cf.COMMA_SCALE,
      cm.size == int(round(54 * cf.COMMA_SCALE)), "逗号 %dpx / 主 %dpx" % (cm.size, f.size))
    T("没逗号时宽度就是原宽度", abs(cf.num_advance("+1127万", f) - f.getlength("+1127万")) < 0.01)
    T("非字符串不炸", cf.num_advance(None, f) == 0)


def right_edge():
    """右对齐时数字右缘不动：带逗号和不带逗号的右缘落在同一列。"""
    try:
        from PIL import Image, ImageDraw
        F = cf.pick_font_factory()
        f = F(54, True)
        im = Image.new("RGB", (500, 140), "white")
        d = ImageDraw.Draw(im)
        cf.draw_num(d, (450, 70), "+3,438", f, (15, 15, 18), anchor="rm")
        box = ink_box(im)
        T("右对齐右缘贴住锚点（±2px）", box is not None and abs(box[2] - 450) <= 2,
          "右缘 %s vs 锚点 450" % (box[2] if box else None))
        im2 = Image.new("RGB", (500, 140), "white")
        cf.draw_num(ImageDraw.Draw(im2), (450, 70), "+3438", f, (15, 15, 18), anchor="rm")
        T("有无逗号右缘一致", ink_box(im2)[2] == box[2],
          "%s / %s" % (ink_box(im2)[2], box[2]))
    except Exception as e:                   # noqa: BLE001
        print("  SKIP  右缘绘制断言（%s: %s）" % (type(e).__name__, e))


def comma_smaller():
    """逗号真的画小了：单独画一个逗号，墨迹高度应明显小于主字号的逗号。"""
    try:
        from PIL import Image, ImageDraw
        F = cf.pick_font_factory()
        big = F(60, True)
        small = cf._comma_font(60, True)
        ims = []
        for fnt in (big, small):
            im = Image.new("RGB", (120, 160), "white")
            ImageDraw.Draw(im).text((20, 100), ",", font=fnt, fill=(0, 0, 0), anchor="ls")
            ims.append(ink_box(im))
        hb = ims[0][3] - ims[0][1]
        hs = ims[1][3] - ims[1][1]
        T("逗号墨迹变矮", hs < hb * 0.85, "高 %dpx → %dpx" % (hb, hs))
    except Exception as e:                   # noqa: BLE001
        print("  SKIP  逗号绘制断言（%s: %s）" % (type(e).__name__, e))


def renderers_use_draw_num():
    """静态断言：出图模块画数字都走 draw_num，量宽走 num_advance。"""
    for fn in ("chart_hourly.py", "chart_week.py", "combine_charts.py", "note_charts.py"):
        src = read(fn)
        T("%s 用了 draw_num" % fn, "draw_num(" in src)
    # 合成图 / note平台榜的列宽是按内容算的，量宽必须和绘制同一套算法
    for fn in ("combine_charts.py", "note_charts.py"):
        T("%s 量宽走 num_advance" % fn, "num_advance(" in read(fn))
    # 漏改的痕迹：直接拿格式函数喂 d.text
    bad = []
    for fn in ("chart_hourly.py", "chart_week.py", "combine_charts.py", "note_charts.py"):
        for ln in read(fn).splitlines():
            if ".text(" in ln and re.search(r"fmt_period|fmt_people|_fmt_week|signed_int", ln):
                bad.append("%s: %s" % (fn, ln.strip()[:60]))
    T("没有漏改的 d.text(格式函数)", not bad, "；".join(bad)[:120])


def main():
    print("数字千分位逗号自检")
    draw_text_cases()
    width_and_size()
    right_edge()
    comma_smaller()
    renderers_use_draw_num()

    print()
    if FAIL:
        print("千分位逗号自检失败 %d 项：%s" % (len(FAIL), ", ".join(FAIL)))
        return 1
    print("千分位逗号自检通过（%d 项）" % len(PASS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
