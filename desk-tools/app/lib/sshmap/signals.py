# -*- coding: utf-8 -*-
"""SSHMap 轻量信号兼容层（api.py 与 terminal.py 共用）。

- @Slot：no-op 装饰器，pywebview 直接暴露公开方法；
- Signal：.connect(cb) 本地订阅（测试可用）+ .emit(*args) 推送；
  未注入前端时静默，便于离线测试。
"""
import json


class Slot:
    def __init__(self, *args, **kwargs):
        pass

    def __call__(self, func):
        return func


class Signal:
    _name = None

    def __set_name__(self, owner, name):
        self._name = name

    def __get__(self, obj, objtype=None):
        if obj is None:
            return self
        key = "_sig_" + (self._name or "anon")
        if not hasattr(obj, key):
            setattr(obj, key, _BoundSignal(obj, self._name))
        return getattr(obj, key)


class _BoundSignal:
    def __init__(self, owner, name):
        self._owner = owner
        self._name = name
        self._callbacks = []

    def connect(self, cb):
        if cb not in self._callbacks:
            self._callbacks.append(cb)
        return cb

    def disconnect(self, cb=None):
        if cb is None:
            self._callbacks = []
        elif cb in self._callbacks:
            self._callbacks.remove(cb)

    def emit(self, *args):
        for cb in list(self._callbacks):
            try:
                cb(*args)
            except Exception:
                pass
        # 若 owner 提供 _emit_to_front（api / session 注入），同步推前端
        try:
            self._owner._emit_to_front(self._name, args)
        except Exception:
            pass


def _j(obj):
    return json.dumps(obj, ensure_ascii=False)


def _parse(value, default):
    if value is None:
        return default
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            return default
    return value
