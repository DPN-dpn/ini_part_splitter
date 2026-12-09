import re
from typing import Optional, Dict
from .base import BaseDrawParser


class TTLParser(BaseDrawParser):
    r"""TTL 시스템 파서.

    아래 세 줄을 drawindexed = _1, _2, 0 으로 취급합니다:

        $\TTL\_1 = 1746
        $\TTL\_2 = 10452
        run = CommandList\TTL\Draw
    """

    _RE_TTL_1 = re.compile(r'\$\\ttl\\?_1\s*=\s*(\d+)')
    _RE_TTL_2 = re.compile(r'\$\\ttl\\?_2\s*=\s*(\d+)')
    _RE_RUN   = re.compile(r'^run\s*=\s*commandlist\\ttl\\draw')

    def __init__(self):
        self._ttl_1: Optional[int] = None
        self._ttl_2: Optional[int] = None

    def reset(self):
        self._ttl_1 = None
        self._ttl_2 = None

    def is_relevant(self, line_lower: str) -> bool:
        if "ttl" not in line_lower:
            return False
        return (
            self._RE_TTL_1.search(line_lower) is not None
            or self._RE_TTL_2.search(line_lower) is not None
            or self._RE_RUN.search(line_lower) is not None
        )

    def feed(self, line: str, line_lower: str):
        m1 = self._RE_TTL_1.search(line_lower)
        if m1:
            self._ttl_1 = int(m1.group(1))
            return

        m2 = self._RE_TTL_2.search(line_lower)
        if m2:
            self._ttl_2 = int(m2.group(1))
            return

    def flush(self, line: str = "", line_lower: str = "") -> Optional[Dict]:
        """run = CommandList\\TTL\\Draw 줄이 왔을 때 파츠 정보를 반환합니다."""
        if not self._RE_RUN.search(line_lower):
            return None
        if self._ttl_1 is None or self._ttl_2 is None:
            return None

        result = {
            "start_index": self._ttl_2,
            "index_count": self._ttl_1,
        }
        # flush 후 상태 초기화 (같은 섹션에서 다음 TTL 블록을 위해)
        self._ttl_1 = None
        self._ttl_2 = None
        return result
