import re
from typing import Optional, Dict
from .base import BaseDrawParser


class DrawIndexedParser(BaseDrawParser):
    """drawindexed = count, start, 0 형식 파서."""

    def __init__(self, variables: Dict[str, int]):
        self._variables = variables

    def reset(self):
        pass  # 상태 없음

    def is_relevant(self, line_lower: str) -> bool:
        return line_lower.startswith("drawindexed")

    def feed(self, line: str, line_lower: str):
        pass  # flush에서 바로 처리

    def flush(self, line: str = "", line_lower: str = "") -> Optional[Dict]:
        """줄을 직접 받아 파싱 결과를 반환합니다."""
        parts_eq = line.split("=", 1)
        if len(parts_eq) != 2:
            return None
        val = parts_eq[1].strip()

        tokens = [t.strip() for t in val.split(",")]
        if len(tokens) < 2:
            return None

        resolved = []
        for token in tokens:
            token_lower = token.lower()
            if token_lower.startswith("$"):
                if token_lower in self._variables:
                    resolved.append(self._variables[token_lower])
                else:
                    return None
            elif token.isdigit():
                resolved.append(int(token))
            else:
                return None

        if len(resolved) >= 3 and resolved[2] != 0:
            return None
        if len(resolved) < 2:
            return None

        return {
            "start_index": resolved[1],
            "index_count": resolved[0],
        }
