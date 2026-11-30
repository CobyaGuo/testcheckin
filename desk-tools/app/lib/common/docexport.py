# -*- coding: utf-8 -*-
"""公共「导出可读文档」UI 辅助：格式选择 + 保存路径 + 写盘（依赖 Qt）。

三产品各自把内存数据聚合成 docgen.Doc，保存在这里统一处理：HTML 单文件 /
Markdown 二选一，可选 cfg 模板，原子写入；不在这里弹结果对话框，调用方用
状态栏反馈即可。path/fmt 显式给定可完全跳过对话框，方便离屏回归测试。
"""
from pathlib import Path

try:
    from PySide6.QtWidgets import QFileDialog
except ImportError:                       # 离屏纯数据测试无 Qt 时仍可导入
    QFileDialog = None

from . import docgen

FILTERS = "HTML 单文件 (*.html);;Markdown (*.md)"
FILTERS_MD = "Markdown (*.md);;HTML 单文件 (*.html)"


def choose_path(parent, default_stem="文档", directory="", fmt=None):
    """弹保存对话框，返回 (路径, 格式)；用户取消返回 ("", "")。

    fmt 显式给定时决定默认后缀与默认过滤器，避免点「导出 Markdown」却
    弹出 .html 默认文件名；用户改选过滤器或写错后缀仍以最终选择为准。
    """
    if QFileDialog is None:
        return "", ""
    fmt = (fmt or "html").lower()
    suffix = ".md" if fmt == "md" else ".html"
    filters = FILTERS_MD if fmt == "md" else FILTERS
    default = (str(Path(directory) / (default_stem + suffix)) if directory
               else default_stem + suffix)
    path, selected = QFileDialog.getSaveFileName(parent, "导出文档", default, filters)
    if not path:
        return "", ""
    chosen = "md" if "Markdown" in selected or str(path).lower().endswith(".md") else "html"
    if chosen == "html" and not str(path).lower().endswith(".html"):
        path += ".html"
    elif chosen == "md" and not str(path).lower().endswith(".md"):
        path += ".md"
    return path, chosen


def export_document(parent, doc, cfg_dir=None, default_stem="文档", path=None, fmt=None):
    """保存文档；返回 (成功与否, 路径/错误信息)。

    path 为空时弹保存对话框；fmt 为 html/md（None 时按路径后缀判定）。
    模板从 cfg_dir/export_template.html 读取，不存在用内置模板。
    """
    if not path:
        path, chosen = choose_path(parent, default_stem,
                                   str(cfg_dir) if cfg_dir else "", fmt=fmt)
        if not path:
            return False, ""
        fmt = fmt or chosen
    fmt = (fmt or ("md" if str(path).lower().endswith(".md") else "html")).lower()
    template = docgen.load_template(cfg_dir) if fmt == "html" else None
    err = docgen.write_document(path, doc, fmt=fmt, template=template)
    if err:
        return False, str(err)
    return True, str(path)


__all__ = ["FILTERS", "FILTERS_MD", "choose_path", "export_document"]
