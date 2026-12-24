# -*- coding: utf-8 -*-
"""FileMap 底部命令 Console 的异步作业引擎。

设计要点：
- 提交即返回：start() 只创建 Popen 与作业记录，立刻返回 jobId；等待与输出泵
  全在 daemon 线程，绝不占用 pywebview 的 WinForms UI 线程（同步
  subprocess.run 会让整个窗口冻结，无法输入/取消/关闭）。
- 流式输出：stdout/stderr 各一线程用 read1(8192) 读取（BufferedReader.read(n)
  会憋到 EOF 才吐出，慢命令结束前看不到任何输出），按 80ms / 4KB 节流推送。
- 增量解码：UTF-8 优先，失败整块回退 GB18030，避免多字节中文跨块乱码；
  编码一旦稳定即固定，终态 flush 残余字节。
- 超时与取消：共走 _stop(reason)，Windows 下 taskkill /T /F 杀整个进程树，
  避免 cmd.exe /c 的孙进程（ping -t 等）残留；已捕获输出照常保留。
- 尾缓存：输出超上限只保留尾部 TAIL_LIMIT 字符并标记截断，不撑爆 JS 桥接。
"""
import codecs
import os
import subprocess
import threading
import time
import uuid

DEFAULT_TIMEOUT = 30
MAX_TIMEOUT = 120
TAIL_LIMIT = 6000
FLUSH_INTERVAL = 0.08
FLUSH_BYTES = 4096


class _ChunkDecoder:
    """流式增量解码器：整块回退编码，避免中文跨 read1 边界变菱形。"""

    def __init__(self):
        self.encoding = "utf-8"
        self._buf = b""

    def decode(self, data, final=False):
        if not data:
            return ""
        self._buf += data
        encodings = [self.encoding] if self.encoding != "utf-8" else ["utf-8", "gb18030"]
        for enc in encodings:
            try:
                text = codecs.getincrementaldecoder(enc)(errors="strict").decode(self._buf, final=final)
                self.encoding = enc
                self._buf = b""
                return text
            except UnicodeDecodeError:
                continue
        # 极端混杂字节：不再无限缓存，按 GB18030 替换输出，保证流不卡死
        text = codecs.getincrementaldecoder("gb18030")(errors="replace").decode(self._buf, final=final)
        self._buf = b""
        return text


class CmdJob:
    __slots__ = ("job_id", "line", "cwd", "pid", "proc", "start", "timeout_sec",
                 "decoders", "pending", "tail", "last_emit", "lock", "stop_reason",
                 "stopping", "timers", "truncated")

    def __init__(self, job_id, line, cwd, proc, timeout_sec):
        self.job_id = job_id
        self.line = line
        self.cwd = cwd
        self.pid = proc.pid or 0
        self.proc = proc
        self.start = time.monotonic()
        self.timeout_sec = timeout_sec
        self.decoders = {False: _ChunkDecoder(), True: _ChunkDecoder()}
        self.pending = {False: "", True: ""}
        self.tail = {False: "", True: ""}
        self.last_emit = self.start
        self.lock = threading.Lock()
        self.stop_reason = ""
        self.stopping = False
        self.timers = []
        self.truncated = False

    def elapsed(self):
        return max(0.0, time.monotonic() - self.start)


def kill_process_tree(pid, proc=None):
    """终止 cmd.exe 及其所有孙进程；返回是否发出终止动作。"""
    if not pid and proc is None:
        return False
    if os.name == "nt" and pid:
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return True
        except Exception:
            pass
    if proc is not None:
        try:
            proc.terminate()
        except Exception:
            pass
        def _kill():
            try:
                if proc.poll() is None:
                    proc.kill()
            except Exception:
                pass
        t = threading.Timer(2.5, _kill)
        t.daemon = True
        t.start()
        return True
    return False


class CmdRunner:
    """管理所有在途命令作业，通过 emit_fn(name, args) 推前端信号。"""

    def __init__(self, emit_fn, timeout_sec=DEFAULT_TIMEOUT):
        self.emit_fn = emit_fn
        self.timeout_sec = max(1, min(MAX_TIMEOUT, int(timeout_sec or DEFAULT_TIMEOUT)))
        self._jobs = {}
        self._lock = threading.Lock()

    def _emit(self, name, *args):
        try:
            return self.emit_fn(name, args)
        except Exception:
            return False

    def start(self, line, cwd):
        """创建异步命令作业并立即返回；失败返回结构化错误。"""
        line = str(line or "").strip()
        if not line:
            return {"ok": False, "error": "空命令"}
        cwd = os.path.abspath(cwd or os.path.expanduser("~"))
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
        try:
            proc = subprocess.Popen(
                line, shell=True, cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=flags,
            )
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        job_id = uuid.uuid4().hex
        job = CmdJob(job_id, line, cwd, proc, self.timeout_sec)
        with self._lock:
            self._jobs[job_id] = job
        self._emit("cmdStatus", job_id, "running", 0.0, job.pid, line)
        for is_error, stream in ((False, proc.stdout), (True, proc.stderr)):
            t = threading.Thread(target=self._pump, args=(job, stream, is_error), daemon=True)
            t.start()
        if job.timeout_sec > 0:
            t = threading.Timer(job.timeout_sec, self._on_timeout, args=(job,))
            t.daemon = True
            job.timers.append(t)
            t.start()
        t = threading.Timer(1.0, self._tick, args=(job,))
        t.daemon = True
        job.timers.append(t)
        t.start()
        wt = threading.Thread(target=self._wait, args=(job,), daemon=True)
        wt.start()
        return {"ok": True, "kind": "cmd", "jobId": job_id,
                "cwd": cwd, "pid": job.pid, "timeoutSec": job.timeout_sec}

    def cancel(self, job_id):
        job = self._jobs.get(str(job_id or ""))
        if job is None:
            return {"ok": False, "error": "命令未在运行"}
        self._stop(job, "cancelled")
        return {"ok": True}

    def cancel_all(self):
        for job in list(self._jobs.values()):
            self._stop(job, "cancelled")

    def _on_timeout(self, job):
        self._stop(job, "timeout")

    def _tick(self, job):
        if job.job_id not in self._jobs or job.stopping:
            return
        self._emit("cmdStatus", job.job_id, "running", round(job.elapsed(), 1), job.pid, job.line)
        t = threading.Timer(1.0, self._tick, args=(job,))
        t.daemon = True
        job.timers.append(t)
        t.start()

    def _stop(self, job, reason):
        if job.stopping or job.job_id not in self._jobs:
            return
        job.stopping = True
        job.stop_reason = reason
        for t in job.timers:
            try:
                t.cancel()
            except Exception:
                pass
        self._emit("cmdStatus", job.job_id, "stopping",
                   round(job.elapsed(), 1), job.pid, job.line)
        t = threading.Thread(target=kill_process_tree, args=(job.pid, job.proc), daemon=True)
        t.start()

    def _pump(self, job, stream, is_error):
        try:
            while True:
                chunk = stream.read1(8192)
                if not chunk:
                    break
                text = job.decoders[is_error].decode(chunk, final=False)
                self._feed(job, text, is_error)
        except AttributeError:
            try:
                import os as _os
                while True:
                    chunk = _os.read(stream.fileno(), 8192)
                    if not chunk:
                        break
                    self._feed(job, job.decoders[is_error].decode(chunk, final=False), is_error)
            except Exception:
                pass
        except Exception:
            pass

    def _feed(self, job, text, is_error):
        if not text:
            return
        with job.lock:
            old = job.tail[is_error]
            merged = old + text
            if len(merged) > TAIL_LIMIT:
                job.truncated = True
                job.tail[is_error] = merged[-TAIL_LIMIT:]
            else:
                job.tail[is_error] = merged
            job.pending[is_error] += text
            now = time.monotonic()
            if len(job.pending[is_error]) < FLUSH_BYTES and now - job.last_emit < FLUSH_INTERVAL:
                return
            out = job.pending[is_error]
            job.pending[is_error] = ""
            job.last_emit = now
        self._emit("cmdOutput", job.job_id, out, is_error)

    def _flush(self, job):
        for is_error in (False, True):
            tail = job.decoders[is_error].decode(b"", final=True)
            with job.lock:
                text = job.pending[is_error] + tail
                job.pending[is_error] = ""
                if text:
                    merged = job.tail[is_error] + tail
                    job.tail[is_error] = merged[-TAIL_LIMIT:]
            if text:
                self._emit("cmdOutput", job.job_id, text, is_error)

    def _wait(self, job):
        try:
            code = job.proc.wait()
        except Exception:
            code = -1
        for is_error, stream in ((False, job.proc.stdout), (True, job.proc.stderr)):
            try:
                stream.close()
            except Exception:
                pass
        self._flush(job)
        for t in job.timers:
            try:
                t.cancel()
            except Exception:
                pass
        elapsed = round(job.elapsed(), 1)
        reason = job.stop_reason
        if reason == "timeout":
            state = "timeout"
        elif reason == "cancelled":
            state = "cancelled"
        else:
            state = "ok" if code == 0 else "fail"
        with self._lock:
            self._jobs.pop(job.job_id, None)
        self._emit("cmdFinished", job.job_id, state, code, elapsed,
                   job.tail[False], job.tail[True], job.truncated)
