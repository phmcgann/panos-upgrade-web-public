"""Login throttling and security headers."""

import threading
import time

# The API docs page loads Swagger UI from a CDN, so it gets no Content-Security-Policy
_CSP_EXEMPT = ("/api/docs", "/openapi.json")
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)


class LoginThrottle:
    """Counts failed logins per address and makes an address wait after too many.

    Kept in memory, so a restart clears it.
    """

    def __init__(self, max_failures: int = 5, lockout_seconds: int = 15 * 60, clock=time.monotonic):
        self.max_failures = max_failures
        self.lockout_seconds = lockout_seconds
        self._clock = clock
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, address: str) -> list[float]:
        cutoff = self._clock() - self.lockout_seconds
        recent = [t for t in self._failures.get(address, []) if t > cutoff]
        if recent:
            self._failures[address] = recent
        else:
            self._failures.pop(address, None)
        return recent

    def wait_seconds(self, address: str) -> int:
        """Seconds this address must wait before it can try again, or 0."""
        if self.max_failures <= 0:
            return 0
        with self._lock:
            recent = self._recent(address)
            if len(recent) < self.max_failures:
                return 0
            return max(1, int(recent[-self.max_failures] + self.lockout_seconds - self._clock()))

    def failed(self, address: str) -> None:
        with self._lock:
            self._recent(address)
            self._failures.setdefault(address, []).append(self._clock())

    def succeeded(self, address: str) -> None:
        with self._lock:
            self._failures.pop(address, None)


async def add_security_headers(request, call_next):
    response = await call_next(request)
    headers = response.headers
    headers.setdefault("X-Content-Type-Options", "nosniff")
    headers.setdefault("X-Frame-Options", "DENY")
    headers.setdefault("Referrer-Policy", "same-origin")
    if not request.url.path.startswith(_CSP_EXEMPT):
        headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
    if request.url.path not in ("/healthz",) and not request.url.path.startswith(("/static/", "/brand/")):
        # Pages show device details and job output; don't leave copies in shared caches
        headers.setdefault("Cache-Control", "no-store")
    return response
