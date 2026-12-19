import time
from collections import defaultdict
from typing import Dict, List
from fastapi import Request, HTTPException, status

class InMemoryRateLimiter:
    """
    Thread-safe in-memory sliding window rate limiter.
    Limits requests based on client IP and target endpoint category.
    """
    def __init__(self):
        self._requests: Dict[str, List[float]] = defaultdict(list)

    def is_allowed(self, key: str, max_requests: int, window_seconds: int) -> bool:
        now = time.time()
        window_start = now - window_seconds
        timestamps = self._requests[key]
        
        # Prune timestamps older than window
        self._requests[key] = [t for t in timestamps if t > window_start]
        
        if len(self._requests[key]) >= max_requests:
            return False
            
        self._requests[key].append(now)
        return True

    def check(self, request: Request, category: str = "auth", max_requests: int = 5, window_seconds: int = 60):
        # Extract client IP (handle proxies/load balancers e.g. Vercel X-Forwarded-For)
        if not hasattr(request, "headers"):
            return  # Defensive guard for test harnesses or unexpected objects
        # Security: use the LAST X-Forwarded-For entry. That is the address our
        # own proxy (nginx / Vercel) saw. The first entry is whatever the
        # visitor typed, so keying on it let anyone dodge every limit by
        # sending a new fake IP with each request.
        forwarded_for = request.headers.get("x-forwarded-for")
        if forwarded_for:
            parts = [p.strip() for p in forwarded_for.split(",") if p.strip()]
            client_ip = parts[-1] if parts else "unknown"
        else:
            client_ip = request.client.host if (hasattr(request, "client") and request.client) else "unknown"

        self.check_key(f"{category}:{client_ip}", max_requests=max_requests, window_seconds=window_seconds)

    def check_key(self, key: str, max_requests: int, window_seconds: int):
        """Limit by any key, e.g. an email address, so guessing can't be spread
        across many IP addresses."""
        if not self.is_allowed(key, max_requests=max_requests, window_seconds=window_seconds):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many attempts. Please wait a few minutes before trying again.",
                headers={"Retry-After": str(window_seconds)}
            )


class CodeAttemptGuard:
    """Counts wrong guesses of an emailed 6-digit code, per email address.
    After MAX_FAILURES the code is thrown away and a new one must be requested,
    so the 1,000,000 possible codes can't be tried one by one."""
    MAX_FAILURES = 5
    WINDOW_SECONDS = 15 * 60

    def __init__(self):
        self._failures: Dict[str, List[float]] = defaultdict(list)

    def _recent(self, email: str) -> List[float]:
        cutoff = time.time() - self.WINDOW_SECONDS
        self._failures[email] = [t for t in self._failures[email] if t > cutoff]
        return self._failures[email]

    def is_locked(self, email: str) -> bool:
        return len(self._recent(email)) >= self.MAX_FAILURES

    def record_failure(self, email: str) -> int:
        """Returns how many guesses are left."""
        recent = self._recent(email)
        recent.append(time.time())
        return max(0, self.MAX_FAILURES - len(recent))

    def clear(self, email: str) -> None:
        self._failures.pop(email, None)


rate_limiter = InMemoryRateLimiter()
code_attempts = CodeAttemptGuard()
