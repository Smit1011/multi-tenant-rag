import re
from typing import List, Dict, Any

CITATION_PATTERN = re.compile(r'\[(\d+)\]')

def validate_citations(answer: str, citation_map: Dict[int, Dict[str, Any]]) -> str:
    cited_ids = set(int(m) for m in CITATION_PATTERN.findall(answer))
    valid_ids = set(citation_map.keys())
    
    invalid_ids = cited_ids - valid_ids
    if invalid_ids:
        for invalid_id in invalid_ids:
            answer = answer.replace(f"[{invalid_id}]", "")
    
    return answer