"""Small, dependency-free security helpers used by the Flask app.

Kept separate from ``app.py`` so they can be unit-tested without a web server.
"""
import threading
import time
from collections import deque
from urllib.parse import urlsplit


class LoginThrottle:
    """Sliding-window failure counter (in-memory, thread-safe).

    A key is blocked once it has ``max_failures`` failures inside the last
    ``window_seconds``. State lives in process memory, so it resets on restart
    and is not shared between worker processes -- fine for the local
    demonstration this project targets, not for a public deployment.
    """

    MAX_TRACKED_KEYS = 10_000  # hard cap so rotating identities cannot grow memory forever

    def __init__(self, max_failures=8, window_seconds=15 * 60, clock=time.monotonic):
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._clock = clock
        self._failures = {}
        self._lock = threading.Lock()

    def _recent(self, key, now):
        """Return the deque of failures for ``key`` with expired entries removed."""
        failures = self._failures.get(key)
        if failures is None:
            return None
        while failures and now - failures[0] >= self.window_seconds:
            failures.popleft()
        if not failures:
            del self._failures[key]
            return None
        return failures

    def is_blocked(self, key):
        with self._lock:
            failures = self._recent(key, self._clock())
            return bool(failures) and len(failures) >= self.max_failures

    def retry_after(self, key):
        """Seconds until the oldest failure expires (0 when not blocked)."""
        with self._lock:
            now = self._clock()
            failures = self._recent(key, now)
            if not failures or len(failures) < self.max_failures:
                return 0
            return max(1, int(self.window_seconds - (now - failures[0])) + 1)

    def record_failure(self, key):
        with self._lock:
            now = self._clock()
            if key not in self._failures and len(self._failures) >= self.MAX_TRACKED_KEYS:
                self._evict_expired(now)
                if len(self._failures) >= self.MAX_TRACKED_KEYS:
                    # Still full of live entries: drop the oldest-inserted key.
                    self._failures.pop(next(iter(self._failures)))
            self._failures.setdefault(key, deque()).append(now)

    def reset(self, key):
        with self._lock:
            self._failures.pop(key, None)

    def _evict_expired(self, now):
        for key in list(self._failures):
            self._recent(key, now)


def safe_next_url(target, fallback):
    """Return ``target`` only if it is a same-site relative path, else ``fallback``.

    Blocks open redirects such as ``https://evil.example``, ``//evil.example``
    and ``/\\evil.example`` (which some browsers treat as protocol-relative).
    """
    if not target or not isinstance(target, str):
        return fallback
    if any(ord(ch) < 32 for ch in target) or '\\' in target:
        return fallback
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        return fallback
    if not target.startswith('/') or target.startswith('//'):
        return fallback
    return target
