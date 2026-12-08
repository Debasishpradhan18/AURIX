"""AURIX M5–M6 Memory Package: short-term context, persistent SQLite, semantic, episodic & procedural intelligence."""

from aurix.memory.extractor import MemoryExtractor, contains_secret_pattern
from aurix.memory.manager import MemoryManager
from aurix.memory.models import (
    EpisodicRecord,
    ExtractionCandidate,
    MemoryRecord,
    MemorySearchHit,
    ProceduralRecord,
)
from aurix.memory.semantic import SemanticMemoryRetriever, compute_text_vector, text_similarity
from aurix.memory.store import SQLiteMemoryStore
from aurix.memory.task_context import TaskContextManager

__all__ = [
    "EpisodicRecord",
    "ExtractionCandidate",
    "MemoryExtractor",
    "MemoryManager",
    "MemoryRecord",
    "MemorySearchHit",
    "ProceduralRecord",
    "SQLiteMemoryStore",
    "SemanticMemoryRetriever",
    "TaskContextManager",
    "compute_text_vector",
    "contains_secret_pattern",
    "text_similarity",
]
