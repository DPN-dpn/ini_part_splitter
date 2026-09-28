from .drawindexed import DrawIndexedParser
from .ttl import TTLParser

# 새 파서를 추가할 때 여기에 등록하세요
ALL_PARSERS = [
    DrawIndexedParser,
    TTLParser,
]
