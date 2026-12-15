#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""榜单图共用的字体工厂 + 数字绘制（需要 Pillow）。

dsp平台分类榜、note平台分类榜、双平台合成图都从这里取字体，**不要再各抄一份候选表**：
2026-11-06 就是合成图那份漏了随仓库分发的字体，云端（Linux 镜像没有中文字体）
整批出豆腐块，而本地用系统雅黑看着完全正常，过了一天翻提交里的 PNG 才发现。

版式靠字重撑层次（72px 大标题、30px 主数据列都是粗体），所以：
  · 优先用仓库自带的思源黑体 / Noto Sans SC VF（17.7MB，SIL OFL，可随包分发）
  · ★该字体默认实例是 **Thin**（极细），必须显式切到 Regular / Bold 实例，
    否则整张图变成发丝线；切实例失败时宁可退回系统字体，也不能让默认实例顶上去
  · 系统中文黑体只作兜底（云端走不到，本地没装 Pillow 时也不会进到这里）

数字里的千分位逗号也归这里管（用户 2026-11-12：「逗号改成英文的、小一点」）：
中文字体自带的逗号又粗又低、两侧留白宽，混在大字号数字里像中文逗号，
所以 `draw_num()` 把逗号单独用 0.68 倍字号画、上提一点、左右收紧。
**画图里凡是可能带千分位逗号的数字，都走 `draw_num()` + `num_advance()`**，
量宽和绘制必须用同一套算法，否则列宽和居中会错开。
"""
import functools
import os

HERE = os.path.dirname(os.path.abspath(__file__))
VF = os.path.join(HERE, "assets", "fonts", "NotoSansSC-VF.ttf")

REG = ["C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyh.ttf",
       "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
       "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
       "/System/Library/Fonts/PingFang.ttc"]
BLD = ["C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/msyhbd.ttf",
       "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
       "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
       "/System/Library/Fonts/PingFang.ttc"]

# 千分位逗号：字号比例 / 占位宽度 / 上提量（都相对主字号）
COMMA_SCALE = 0.68
COMMA_CELL = 0.20
COMMA_RAISE = 0.05

# ---------------- 榜单图设计令牌 ----------------
# 黑粗 (15,15,18) / 灰 (126,126,134) 的像素口径见 references（改完要用 getpixel 验）。
# GREY（列头那档灰）与 FAINT（各文件 200/216 不一，留本地定义）不在此列。
INK = (15, 15, 18)
GREY = (154, 154, 162)
MID = (126, 126, 134)
HAIR = (232, 232, 236)


def spaced(d, x, y, text, font, fill, spacing=3, right=False):
    """逐字符绘制并加字距（杂志标题感）；right=True 时右对齐，返回总宽。

    榜单图家族（chart_hourly / chart_week / combine_charts / chart_studio /
    note_charts）原来各抄一份嵌套实现，2026-11-14 收敛到这里。
    """
    ws = [d.textlength(ch, font=font) for ch in text]
    total = sum(ws) + spacing * max(0, len(text) - 1)
    if right:
        x -= total
    for ch, w in zip(text, ws):
        d.text((x, y), ch, font=font, fill=fill, anchor="lm")
        x += w + spacing
    return total


def spaced_width(d, text, font, spacing=3):
    """spaced() 的量宽版（不落笔）。"""
    return sum(d.textlength(ch, font=font) for ch in text) + spacing * max(0, len(text) - 1)


def _pick(paths, size):
    from PIL import ImageFont

    for p in paths:
        if os.path.isfile(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    # 绝不静默返回 load_default()：那是位图字体，不含中文，画出来整张图都是
    # 豆腐块，而流程照样「成功」、云端照样 git add -A 提交一批坏图，隔一天
    # 翻提交才发现（2026-11-06 踩过）。宁可这一轮出图失败，也不能产出坏图。
    raise RuntimeError(
        "找不到可用中文字体：VF=%s（存在=%s），系统候选=%s；"
        "云端请确认 assets/fonts 随仓库分发、Pillow 支持可变字体"
        % (VF, os.path.isfile(VF), "、".join(BLD if size >= 30 else REG)[:120]))


def _vf(size, bold):
    from PIL import ImageFont

    if not os.path.isfile(VF):
        return None
    try:
        f = ImageFont.truetype(VF, size)
        f.set_variation_by_name("Bold" if bold else "Regular")
        return f
    except Exception as e:
        print("字体警告：可变字体实例切换失败（%s: %s），改用系统字体"
              % (type(e).__name__, e))
        return None


@functools.lru_cache(maxsize=256)
def F(size, bold=False):
    """取一个字体对象（size 为像素字号，bold 切粗体实例）。

    lru_cache：VF 17.7MB，ImageFont.truetype 每次调用都重新解析一遍；
    周表两层图的逐格绘制一张图要取几百次字体，缓存后只解析一次
    （与 _comma_font 同款思路）。
    """
    return _vf(size, bold) or _pick(BLD if bold else REG, size)


def pick_font_factory():
    """返回 F(size, bold=False)；保留旧签名，老代码 `F = pick_font_factory()` 照用。"""
    return F


# ---------------- 数字（千分位逗号） ----------------

_comma_cache = {}


def _is_bold(font):
    try:
        return "bold" in str(font.getname()[1]).lower()
    except Exception:
        return False


def _comma_font(size, bold):
    """逗号专用字体：同一套字体、更小一号，按 (size, bold) 缓存。"""
    key = (int(size), bool(bold))
    f = _comma_cache.get(key)
    if f is None:
        f = F(max(1, int(round(size * COMMA_SCALE))), bold)
        _comma_cache[key] = f
    return f


def num_advance(text, font):
    """带逗号的数字占多宽：逗号按 COMMA_CELL 收紧，其余原样量。"""
    if not isinstance(text, str):
        return 0
    if "," not in text:
        return font.getlength(text)
    seg = sum(font.getlength(p) for p in text.split(","))
    return seg + text.count(",") * font.size * COMMA_CELL


def draw_num(d, xy, text, font, fill, anchor="rm"):
    """画可能带千分位逗号的数字，逗号换成「英文小逗号」的观感。

    · 没有逗号时退化成一次 d.text()，像素与旧代码完全一致
    · 支持 anchor 的首字母 l/m/r 和第二位 m/s（基线），与 d.text() 同义
    """
    if not isinstance(text, str) or "," not in text:
        d.text(xy, text, font=font, fill=fill, anchor=anchor)
        return

    size = font.size
    cm = _comma_font(size, _is_bold(font))
    cell = size * COMMA_CELL

    x, y = xy
    ha = anchor[0]
    va = anchor[1] if len(anchor) > 1 else "m"
    total = num_advance(text, font)
    if ha == "r":
        x -= total
    elif ha == "m":
        x -= total / 2

    asc, desc = font.getmetrics()
    if va == "m":
        base = y + (asc - desc) / 2.0
    elif va == "s":
        base = y
    elif va == "a":
        base = y + asc
    elif va == "b":
        base = y - desc
    else:                                    # 't' 等少见锚点按 em 顶处理
        base = y + asc

    segs = text.split(",")
    for i, s in enumerate(segs):
        d.text((x, base), s, font=font, fill=fill, anchor="ls")
        x += font.getlength(s)
        if i < len(segs) - 1:
            gap = (cell - cm.getlength(",")) / 2.0
            d.text((x + gap, base - size * COMMA_RAISE), ",", font=cm,
                   fill=fill, anchor="ls")
            x += cell
