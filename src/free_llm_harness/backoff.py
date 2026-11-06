from __future__ import annotations

import email.utils
import random
import time
from datetime import datetime, timezone
from typing import Optional


RETRYABLE_HTTP_STATUSES = {408, 409, 425, 429, 500, 502, 503, 504}


class DecorrelatedJitterBackoff:
    """Decorrelated jitter backoff (AWS-style) with Retry-After awareness.

    next = min(cap, random(base, prev * 3))
    """

    def __init__(
        self,
        base_delay_s: float = 0.25,
        cap_delay_s: float = 15.0,
        max_attempts: int = 5,
        retry_budget_s: float = 60.0,
        seed: Optional[int] = None,
    ) -> None:
        if base_delay_s <= 0:
            raise ValueError("base_delay_s must be > 0")
        if cap_delay_s < base_delay_s:
            raise ValueError("cap_delay_s must be >= base_delay_s")
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if retry_budget_s <= 0:
            raise ValueError("retry_budget_s must be > 0")

        self.base_delay_s = base_delay_s
        self.cap_delay_s = cap_delay_s
        self.max_attempts = max_attempts
        self.retry_budget_s = retry_budget_s
        self._rand = random.Random(seed)

    @staticmethod
    def _parse_retry_after(header_value: str) -> Optional[float]:
        value = (header_value or "").strip()
        if not value:
            return None

        if value.isdigit():
            return max(0.0, float(value))

        try:
            dt = email.utils.parsedate_to_datetime(value)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            delta = (dt - datetime.now(timezone.utc)).total_seconds()
            return max(0.0, delta)
        except Exception:
            return None

    def should_retry(self, attempt: int, status: int, is_network_error: bool) -> bool:
        if attempt >= self.max_attempts:
            return False
        if is_network_error:
            return True
        return status in RETRYABLE_HTTP_STATUSES

    def compute_delay_s(self, previous_delay_s: float, retry_after_header: Optional[str]) -> float:
        retry_after_s = self._parse_retry_after(retry_after_header or "")
        low = self.base_delay_s
        high = max(self.base_delay_s, previous_delay_s * 3.0)
        jitter_delay = min(self.cap_delay_s, self._rand.uniform(low, high))
        if retry_after_s is None:
            return jitter_delay
        return min(self.cap_delay_s, max(jitter_delay, retry_after_s))

    def sleep(self, delay_s: float, started_at: float) -> bool:
        if delay_s <= 0:
            return True
        elapsed = time.time() - started_at
        if elapsed + delay_s > self.retry_budget_s:
            return False
        time.sleep(delay_s)
        return True
