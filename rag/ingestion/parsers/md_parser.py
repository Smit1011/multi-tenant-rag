import re
from pathlib import Path
from typing import List
from .base import Parser, Section, ParsedDocument

class MDParser(Parser):
    def supported_extensions(self) -> List[str]:
        return ['.md', '.markdown']

    def parse(self, file_path: Path) -> ParsedDocument:
        content = file_path.read_text(encoding='utf-8')
        sections = []

        pattern = re.compile(r'^(#+)\s+(.*)$', re.MULTILINE)
        matches = list(pattern.finditer(content))

        if not matches:
            sections.append(Section("Preamble", content, 0, len(content)))
        else:
            if matches[0].start() > 0:
                sections.append(Section("Preamble", content[:matches[0].start()], 0, matches[0].start()))

            for i in range(len(matches)):
                start = matches[i].start()
                end = matches[i + 1].start() if i + 1 < len(matches) else len(content)
                title = matches[i].group(2)
                sections.append(Section(title, content[start:end], start, end))

        return ParsedDocument(file_path.name, sections)