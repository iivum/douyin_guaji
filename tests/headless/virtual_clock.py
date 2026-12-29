from datetime import datetime, timedelta


class VirtualClock:
    """确定性虚拟时钟，消除测试中的真实 sleep 并支持时间推进回调。"""

    def __init__(self, start_dt=None):
        self._current = start_dt or datetime(2026, 6, 1, 14, 0, 0)
        self.sleep_history = []
        self.total_slept = 0.0
        self._on_advance_hooks = []

    def add_on_advance_hook(self, hook):
        self._on_advance_hooks.append(hook)

    def now(self):
        return self._current

    def time(self):
        return self._current.timestamp()

    def set_datetime(self, dt):
        self._current = dt

    def advance(self, seconds):
        seconds = float(seconds)
        self._current = self._current + timedelta(seconds=seconds)
        for hook in list(self._on_advance_hooks):
            hook(seconds, self._current)

    def sleep(self, seconds):
        seconds = float(seconds)
        self.sleep_history.append(seconds)
        self.total_slept += seconds
        self.advance(seconds)
