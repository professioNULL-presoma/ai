"""대화형 조회와 분리한 로컬 일괄 검증 전용 클라이언트."""
from collections import Counter
from http.client import HTTPException
from time import monotonic, sleep
from urllib.error import HTTPError

from engine.market.public_data import _remote


class BatchFetch:
    """일시적 통신 문제만 재시도하며 기간과 실제 호출 수를 제한한다."""

    def __init__(self, *, seconds=180, calls=250, timeout=8, attempts=3):
        self._deadline = monotonic() + seconds
        self._remaining = calls
        self._attempts = attempts
        self._request = _remote(budget=seconds, timeout=timeout)
        self.requests = Counter()
        self.retries = 0

    def __call__(self, url: str, params: dict[str, str]) -> bytes:
        for attempt in range(self._attempts):
            if self._remaining <= 0 or monotonic() >= self._deadline:
                raise TimeoutError
            if attempt:
                sleep(min(0.4 * 2 ** (attempt - 1), 3.2))
                self.retries += 1
                if monotonic() >= self._deadline:
                    raise TimeoutError
            self._remaining -= 1
            self.requests[url.rsplit("/", 1)[-1]] += 1
            try:
                return self._request(url, params)
            except HTTPError as error:
                if error.code not in (502, 503, 504):
                    raise OSError from None
            except (OSError, HTTPException):
                pass
        raise OSError
