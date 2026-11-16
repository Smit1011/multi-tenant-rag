from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import List

@dataclass
class Section:
    title: str
    content: str
    char_start: int
    char_end: int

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

def get_parser(extension: str) -> Parser:
    from .md_parser import MDParser
    if extension.lower() in ('.md', '.markdown'):
        return MDParser()
    raise ValueError(f"No parser for extension: {extension}")