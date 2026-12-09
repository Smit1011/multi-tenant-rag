import re
from typing import Dict, Any

# Match both formats: [1], [2] and 【S1】, 【B1】, 【1】, 【2】
CITATION_PATTERN = re.compile(r'[\[【]([SB]?\d+)[\]】]')

def validate_citations(answer: str, citation_map: Dict[int, Dict[str, Any]]) -> str:
    cited_raw = CITATION_PATTERN.findall(answer)
    cited_ids = set()
    for m in cited_raw:
        # Extract numeric part (remove S/B prefix if present)
        num = int(re.sub(r'[SB]', '', m))
        cited_ids.add(num)

    valid_ids = set(citation_map.keys())

    invalid_ids = cited_ids - valid_ids
    if invalid_ids:
        for invalid_id in invalid_ids:
            # Remove both formats
            answer = answer.replace(f"[{invalid_id}]", "")
            answer = answer.replace(f"【{invalid_id}】", "")
            answer = answer.replace(f"【S{invalid_id}】", "")
            answer = answer.replace(f"【B{invalid_id}】", "")

    return answer