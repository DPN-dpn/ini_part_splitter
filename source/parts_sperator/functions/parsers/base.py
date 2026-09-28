from abc import ABC, abstractmethod
from typing import Optional, Dict


class BaseDrawParser(ABC):
    """모든 draw 파서의 공통 인터페이스.

    새로운 draw 시스템(예: TTL2, SomeOtherSystem 등)을 지원하려면
    이 클래스를 상속받아 세 메서드를 구현하고, parsers/__init__.py의
    ALL_PARSERS 리스트에 추가하세요.
    """

    def reset(self):
        """파서 내부 상태를 초기화합니다."""
        pass

    @abstractmethod
    def is_relevant(self, line_lower: str) -> bool:
        """이 줄이 이 파서와 관련 있는 줄인지 여부를 반환합니다.
        
        필터링 단계에서 사용됩니다. True를 반환하면 해당 줄이
        파서로 전달됩니다.
        """
        ...

    @abstractmethod
    def feed(self, line: str, line_lower: str):
        """관련 줄을 파서에 공급합니다. 내부 상태를 누적합니다."""
        ...

    @abstractmethod
    def flush(self) -> Optional[Dict]:
        """누적된 상태에서 파츠 정보를 반환하고 상태를 초기화합니다.

        반환값:
            {"start_index": int, "index_count": int, "comment": str|None}
            또는 아직 완성되지 않은 상태면 None.
        """
        ...
