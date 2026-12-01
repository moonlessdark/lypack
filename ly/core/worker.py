"""后台任务 + 进度回调（Tk 线程安全）。"""

from __future__ import annotations

import queue
import threading
import traceback
from typing import Any, Callable

import tkinter as tk


class Progress:
    """传给后台函数的进度对象，同时提供取消查询。"""

    def __init__(self, task: "BackgroundTask") -> None:
        self._task = task

    def __call__(self, done: int, total: int, message: str = "") -> None:
        self._task._queue.put(("progress", done, total, message))

    def stage(self, message: str) -> None:
        self._task._queue.put(("progress", None, None, message))

    def cancelled(self) -> bool:
        return self._task.cancel_event.is_set()


class BackgroundTask:
    """在后台线程执行 work(progress)，完成后在主线程回调。

    work 签名：work(progress: Progress) -> Any
    on_done(result)；on_error(exception, traceback_text)
    """

    def __init__(
        self,
        widget: tk.Misc,
        work: Callable[[Progress], Any],
        *,
        on_done: Callable[[Any], None] | None = None,
        on_error: Callable[[Exception, str], None] | None = None,
        on_progress: Callable[[int | None, int | None, str], None] | None = None,
        poll_ms: int = 60,
    ) -> None:
        self.widget = widget
        self.work = work
        self.on_done = on_done
        self.on_error = on_error
        self.on_progress = on_progress
        self.poll_ms = poll_ms
        self._queue: queue.Queue = queue.Queue()
        self.cancel_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._finished = False

    def start(self) -> "BackgroundTask":
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self.widget.after(self.poll_ms, self._poll)
        return self

    def cancel(self) -> None:
        self.cancel_event.set()

    def _run(self) -> None:
        try:
            result = self.work(Progress(self))
            self._queue.put(("done", result))
        except Exception as exc:  # noqa: BLE001
            self._queue.put(("error", exc, traceback.format_exc()))

    def _poll(self) -> None:
        try:
            while True:
                item = self._queue.get_nowait()
                kind = item[0]
                if kind == "progress":
                    if self.on_progress:
                        self.on_progress(item[1], item[2], item[3])
                elif kind == "done":
                    self._finished = True
                    if self.on_done:
                        self.on_done(item[1])
                    return
                elif kind == "error":
                    self._finished = True
                    if self.on_error:
                        self.on_error(item[1], item[2])
                    return
        except queue.Empty:
            pass
        if not self._finished:
            self.widget.after(self.poll_ms, self._poll)
