import re
from typing import List, Dict, Iterable, Optional, Tuple
from dataclasses import dataclass, asdict

from .parsers import ALL_PARSERS
from .parsers.drawindexed import DrawIndexedParser


_COMMENT_RE = re.compile(r"^[;#]\s*(.*?)(?:\s*\(\d+\))?\s*$")
_VAR_RE = re.compile(r"(?:global\s+)?(\$\w+)\s*=\s*(\d+)", re.IGNORECASE)


@dataclass
class PartInfo:
    name: str
    start_index: int
    index_count: int
    meta: Optional[Dict] = None


def _extract_draw_entries_from_lines(
    lines: Iterable[str], counter: int, variables: Dict[str, int]
) -> Tuple[List[PartInfo], int]:
    """섹션 줄 목록을 받아 등록된 모든 파서로 파츠 정보를 추출합니다."""

    # 파서 인스턴스 생성
    parsers = []
    for cls in ALL_PARSERS:
        if cls is DrawIndexedParser:
            parsers.append(cls(variables))
        else:
            parsers.append(cls())

    def _parse_comment(line: str) -> str:
        m = _COMMENT_RE.match(line)
        return m.group(1).strip() if m else line.lstrip(";#").strip()

    temp_results = []
    seen_values: set = set()
    last_comment: Optional[str] = None

    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        line_lower = line.lower()

        # 주석 추적
        if line.startswith(";") or line.startswith("#"):
            last_comment = _parse_comment(line)
            continue

        # 관련 파서 탐색
        for parser in parsers:
            if not parser.is_relevant(line_lower):
                continue

            # drawindexed 파서는 한 줄로 바로 결과가 나옴
            if isinstance(parser, DrawIndexedParser):
                result = parser.flush(line=line, line_lower=line_lower)
            else:
                # 누적 파서: 값 저장
                parser.feed(line, line_lower)
                result = parser.flush(line=line, line_lower=line_lower)

            if result is None:
                break

            key = (result["index_count"], result["start_index"], 0)
            if key in seen_values:
                break
            seen_values.add(key)
            temp_results.append({**result, "comment": last_comment})
            break  # 한 줄은 한 파서만 처리

    # 주석 그룹별 이름 결정 (O(N) 카운터 방식)
    comment_totals: Dict[str, int] = {}
    for item in temp_results:
        c = item["comment"]
        if c:
            comment_totals[c] = comment_totals.get(c, 0) + 1

    comment_seen: Dict[str, int] = {}
    out: List[PartInfo] = []
    for item in temp_results:
        c = item["comment"]
        if c:
            if comment_totals[c] == 1:
                name = c
            else:
                idx = comment_seen.get(c, 0) + 1
                comment_seen[c] = idx
                name = f"{c}_{idx}"
        else:
            name = f"part_{counter}"
            counter += 1

        out.append(
            PartInfo(
                name=name,
                start_index=item["start_index"],
                index_count=item["index_count"],
                meta={"comment": c},
            )
        )

    return out, counter


def _build_parts_map_dataclass(
    sections: Dict[str, Iterable[str]], resource: str
) -> List[PartInfo]:
    if not sections or not resource:
        return []

    def _strip_inline_comment(s: str) -> str:
        for sep in (";", "#"):
            idx = s.find(sep)
            if idx != -1:
                s = s[:idx]
        return s.strip()

    # 전체 섹션에서 전역 변수 수집
    variables: Dict[str, int] = {}
    for sec_name, lines in sections.items():
        for line in lines:
            if "$" not in line:
                continue
            line = _strip_inline_comment(line)
            if "$" not in line:
                continue
            match = _VAR_RE.search(line)
            if match:
                variables[match.group(1).lower()] = int(match.group(2))

    # TextureOverride 섹션에서 ib = {resource} 이후 구간 수집
    ranges = []
    for sec, lines in sections.items():
        if not sec.startswith("TextureOverride"):
            continue
        current_resource = None
        start_idx = None
        for idx, raw_line in enumerate(lines):
            l = raw_line.strip()
            if not l:
                continue
            if l.lower().startswith("ib"):
                parts = l.split("=", 1)
                if len(parts) == 2:
                    ib_val = _strip_inline_comment(parts[1])
                    if current_resource == resource and start_idx is not None:
                        ranges.append((sec, start_idx, idx))
                    if ib_val == resource:
                        current_resource = ib_val
                        start_idx = idx
                    else:
                        current_resource = ib_val
                        start_idx = None
        if current_resource == resource and start_idx is not None:
            ranges.append((sec, start_idx, len(lines)))

    # 중복 제거(순서 유지)
    seen_ranges: set = set()
    ordered_ranges = []
    for r in ranges:
        if r not in seen_ranges:
            seen_ranges.add(r)
            ordered_ranges.append(r)

    # 각 범위에서 파츠 추출
    counter = 1
    parts: List[PartInfo] = []
    for sec, start, end in ordered_ranges:
        raw_lines = sections.get(sec, ())
        sec_lines = raw_lines[start:end] if isinstance(raw_lines, (list, tuple)) else list(raw_lines)[start:end]
        new_parts, counter = _extract_draw_entries_from_lines(sec_lines, counter, variables)
        parts.extend(new_parts)

    return parts


def build_parts_map(sections: Dict[str, Iterable[str]], resource: str) -> List[Dict]:
    parts = _build_parts_map_dataclass(sections, resource)

    # (start_index, index_count) 기준 중복 제거 — 첫 등장 우선 보존
    seen: set = set()
    unique_parts = []
    for p in parts:
        key = (p.start_index, p.index_count)
        if key in seen:
            continue
        seen.add(key)
        unique_parts.append(p)

    return [asdict(p) for p in unique_parts]
