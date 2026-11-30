# -*- coding: utf-8 -*-
"""公共「用系统默认方式打开 URL / 本地路径」入口。

CommandMap 链接命令与 FileMap 虚拟链接共用，返回 None 表示成功，
否则返回错误文本（调用方负责提示，不在这里弹窗）。
"""
import os
import subprocess
import sys
import webbrowser

_URL_PREFIXES = ("http://", "https://", "file://", "ftp://")


def is_url_target(target):
    """命令体/路径是否应交给浏览器而不是系统文件关联。"""
    text = (target or "").strip().lower()
    return text.startswith("www.") or text.startswith(_URL_PREFIXES)


def open_target(target):
    """用系统默认程序打开 URL 或本地路径；成功返回 None，失败返回错误文本。"""
    text = str(target or "").strip()
    if not text:
        return "目标为空"
    try:
        if text.lower().startswith("www."):
            text = "https://" + text
        if is_url_target(text):
            webbrowser.open(text)
            return None
        if os.name == "nt":
            os.startfile(text)              # noqa: S606 - 本地路径，非外部输入
        elif sys.platform == "darwin":
            subprocess.Popen(["open", text])
        else:
            subprocess.Popen(["xdg-open", text])
        return None
    except Exception as exc:
        return str(exc)
