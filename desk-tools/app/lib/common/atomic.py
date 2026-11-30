# -*- coding: utf-8 -*-
"""公共原子写：同目录临时文件 → flush → fsync → os.replace。

返回 None 表示成功，否则返回错误文本；临时文件在任何失败路径都会被清理。
三个模块的载荷组装各不相同，因此这里只接收序列化前的 payload。

编码约定：产物写无 BOM 的 utf-8，与 fields.read_json_file 的 utf-8-sig 配对
（utf-8-sig 读取无 BOM 与带 BOM 文件都正常）。这里不写 BOM 是为了不破坏
既有以 utf-8 读取产物的调用方；读取侧已兼容两种编码，故不对称由读取侧收敛。
"""
import json
import os
import tempfile
from pathlib import Path


def atomic_write_bytes(path, data, *, on_error=None):
    """原子写入字节：同目录临时文件 → flush → fsync → os.replace。

    JSON 与文本导出共用这一份实现，避免各产品复制临时文件/清理逻辑。
    返回 None 表示成功，否则返回错误文本。
    """
    path = Path(path)
    tmp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        tmp = None
        return None
    except Exception as exc:
        text = str(exc)
        if on_error is not None:
            try:
                on_error(text)
            except Exception:
                pass
        return text
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def atomic_write_text(path, text, *, on_error=None):
    """原子写入 UTF-8 文本（无 BOM），用于文档导出等纯文本产物。"""
    return atomic_write_bytes(path, str(text).encode("utf-8"), on_error=on_error)


def atomic_write_json(path, payload, *, on_error=None, ensure_ascii=False, indent=2):
    """原子写入 JSON；on_error 收到错误文本，返回值与错误文本相同。"""
    text = json.dumps(payload, ensure_ascii=ensure_ascii, indent=indent) + "\n"
    return atomic_write_text(path, text, on_error=on_error)
