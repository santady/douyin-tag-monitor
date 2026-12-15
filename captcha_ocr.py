#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""豆瓣图片验证码的本地识别（ddddocr），**只在真遇到验证码时才装、才加载**。

为什么单独一个模块：
- 打码依赖很重（ddddocr + onnxruntime，解压后近百 MB），而验证码是**低频事件**
  （2026-11-08 深夜出现过一次，之后没再遇到）。为一件几天才发生一次的事，让
  每小时都跑的 Gitee 流水线多装 100MB，不值当。
- 所以这里做成**懒加载**：平时 `import captcha_ocr` 零成本；第一次真要打码时才
  `ensure()` → 没装就 pip 装一次（走阿里云源，官方源在 Gitee 机器上慢到离谱）。
  装不上就返回 None，调用方退回「停手 + 告警」的老行为，绝不会因为打码坏了而
  把发帖流程带崩。

伦理/风险（2026-11-10 跟用户确认过）：
验证码本身就是豆瓣的风控信号。识别成功率高不代表该一直硬解 —— 调用方必须
「失败一两次就停」，别把账号往封的方向推。要关掉打码：`CAPTCHA_OCR=0`。
"""
import os
import subprocess
import sys

MIRROR = os.environ.get("CAPTCHA_OCR_PIP_INDEX") or \
    "https://mirrors.aliyun.com/pypi/simple/"
CHARS = 4                     # 豆瓣发帖/回帖的图基本都是 4 位字母数字

_state = {"ocr": None, "tried": False, "why": "还没试过"}


def enabled():
    """环境变量总开关：CAPTCHA_OCR=0/false/no 时彻底不打码"""
    return os.environ.get("CAPTCHA_OCR", "1").strip().lower() not in ("0", "false", "no", "off")


def _import_ddddocr():
    try:
        import ddddocr                      # noqa: F401
        return ddddocr
    except Exception:                       # noqa: BLE001
        return None


def ensure(auto_install=True):
    """确保 ddddocr 可用 -> (模块或 None, 说明)

    只在第一次调用时做真正的工作，结果缓存住（一次流水线里发 6 条帖也只会检查一次）。
    """
    if _state["ocr"] is not None or _state["tried"]:
        return _state["ocr"], _state["why"]

    _state["tried"] = True
    mod = _import_ddddocr()
    if mod is not None:
        _state["ocr"], _state["why"] = mod, "ddddocr 已就绪"
        return _state["ocr"], _state["why"]

    if not auto_install:
        _state["why"] = "没装 ddddocr（且不允许自动安装）"
        return None, _state["why"]

    print("   打码依赖没装，试着装一次（%s）…" % MIRROR)
    cmd = [sys.executable, "-m", "pip", "install", "--quiet",
           "-i", MIRROR, "--timeout", "60", "ddddocr"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()[-1:] or [""]
    except Exception as e:                  # noqa: BLE001
        _state["why"] = "装 ddddocr 失败：%s: %s" % (type(e).__name__, e)
        return None, _state["why"]

    mod = _import_ddddocr()
    if mod is None:
        _state["why"] = "装了但导入不了：%s" % (tail[0][:120] or "见流水线日志")
        return None, _state["why"]
    _state["ocr"], _state["why"] = mod, "ddddocr 装上并导入成功"
    print("   " + _state["why"])
    return _state["ocr"], _state["why"]


def solve(img_bytes):
    """识别一张验证码图 -> (文本或 None, 说明)

    只在「长度=4 且全是字母数字」时采信：豆瓣的图就这规格，
    出现过长/含符号的结果基本都是模型瞎猜，宁可判失败让调用方停手。
    """
    if not img_bytes:
        return None, "没有图片数据"
    mod, why = ensure()
    if mod is None:
        return None, why
    if _state.get("engine") is None:
        try:
            # show_ad=False：别让它往 stdout 打广告，流水线日志要干净
            _state["engine"] = mod.DdddOcr(show_ad=False)
        except Exception as e:              # noqa: BLE001
            return None, "ddddocr 初始化失败：%s: %s" % (type(e).__name__, e)
    try:
        text = (_state["engine"].classification(img_bytes) or "").strip()
    except Exception as e:                  # noqa: BLE001
        return None, "识别出错：%s: %s" % (type(e).__name__, e)
    if len(text) != CHARS or not text.isalnum():
        return None, "识别结果不像验证码（%r，期望 %d 位字母数字）" % (text, CHARS)
    return text, "识别为 %s" % text
