from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional


@dataclass
class Section:
    title: str
    content: str
    char_start: int
    char_end: int
    page: Optional[int] = None


@dataclass
class ParsedDocument:
    filename: str
    sections: List[Section]


class Parser(ABC):
    @abstractmethod
    def parse(self, file_path: Path) -> ParsedDocument:
        pass

    @abstractmethod
    def supported_extensions(self) -> List[str]:
        pass


_MIME_TO_EXT = {
    "text/markdown": ".md",
    "text/x-markdown": ".md",
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "text/plain": ".txt",
}


def get_parser(extension_or_mime: str) -> Parser:
    from .docx_parser import DOCXParser
    from .md_parser import MDParser
    from .pdf_parser import PDFParser
    from .txt_parser import TXTParser

    key = _MIME_TO_EXT.get(extension_or_mime.lower(), extension_or_mime.lower())
    if key in (".md", ".markdown"):
        return MDParser()
    if key == ".pdf":
        return PDFParser()
    if key == ".docx":
        return DOCXParser()
    if key == ".txt":
        return TXTParser()
    raise ValueError(f"No parser for extension or MIME type: {extension_or_mime}")