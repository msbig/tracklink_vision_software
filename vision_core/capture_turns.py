"""主进程按请求顺序分配 MVS 调用权。每个 worker 使用独立管道。"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
import threading
import time


class CaptureTurns:
    def __init__(self):
        self._condition = threading.Condition()
        self._queue = deque()
        self._holder = None

    def connect(self, ctx, line_id):
        parent, child = ctx.Pipe()
        thread = threading.Thread(target=self._serve, args=(parent, line_id),
                                  name=f"mvs-turn-{line_id}", daemon=True)
        thread.start()
        return child

    @contextmanager
    def _grant(self, line_id, operation):
        ticket = object()
        with self._condition:
            self._queue.append(ticket)
            self._condition.wait_for(lambda: self._queue[0] is ticket)
            self._holder = (line_id, operation, time.monotonic())
        try:
            yield
        finally:
            with self._condition:
                self._holder = None
                self._queue.popleft()
                self._condition.notify_all()

    def _serve(self, connection, line_id):
        # Only the parent owns the queue. EOF on a native worker crash also
        # leaves this context, so a dead client cannot strand a shared mutex.
        with connection:
            try:
                while True:
                    operation = connection.recv_bytes(16).decode("ascii")
                    with self._grant(line_id, operation):
                        connection.send_bytes(b"+")
                        if connection.recv_bytes(1) != b"-":
                            return
            except (EOFError, OSError):
                return

    def expire(self, now, timeout, terminate_owner):
        # Check and terminate under the same condition. A delayed watchdog
        # must never kill the next holder of this turn.
        with self._condition:
            if self._holder:
                line_id, operation, since = self._holder
                if now - since > timeout:
                    terminate_owner(line_id, operation, now - since)


@contextmanager
def sdk_turn(connection, operation):
    if connection is None:
        yield
        return
    connection.send_bytes(operation.encode("ascii"))
    if connection.recv_bytes(1) != b"+":
        raise RuntimeError("相机调度管道未授予 SDK 调用权")
    try:
        yield
    finally:
        connection.send_bytes(b"-")
