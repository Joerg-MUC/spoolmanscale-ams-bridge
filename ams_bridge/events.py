"""A short in-memory log of what the bridge did, shown in the web interface."""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable, Deque, Dict, List, Optional, Tuple


class Events:
    """The last events, newest first. `log` also gets every line (None: keep it in memory only)."""

    def __init__(self, size: int = 100, log: Optional[Callable[[str], None]] = None):
        self._lock = threading.Lock()
        self._items: Deque[Tuple[float, str]] = deque(maxlen=size)
        self._log = log

    def add(self, text: str) -> None:
        with self._lock:
            self._items.appendleft((time.time(), text))
        if self._log:
            self._log(text)

    def recent(self, n: int = 50) -> List[Dict[str, str]]:
        with self._lock:
            items = list(self._items)[:n]
        return [{"time": time.strftime("%H:%M:%S", time.localtime(t)), "text": text} for t, text in items]
