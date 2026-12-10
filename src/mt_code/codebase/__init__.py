"""Codebase intelligence: seed a resource map, read code on demand, analyse, monitor.

``CodebaseService`` is the only entry point other packages should use.
"""

from mt_code.codebase.access.guard import CodeAccessError
from mt_code.codebase.models import (
    ArchitectureSummary,
    CallEdge,
    ChangeSet,
    CodeRef,
    EntryPoint,
    FileSummary,
    ProjectBrief,
    ReadResult,
    ResourceMap,
    SegmentAnalysis,
    Symbol,
    SymbolLookup,
)
from mt_code.codebase.service import CodebaseService
from mt_code.codebase.settings import CodebaseSettings
from mt_code.codebase.sources import LocalDirSource, RepoSource

__all__ = [
    "ArchitectureSummary",
    "CallEdge",
    "ChangeSet",
    "CodeAccessError",
    "CodeRef",
    "CodebaseService",
    "CodebaseSettings",
    "EntryPoint",
    "FileSummary",
    "LocalDirSource",
    "ProjectBrief",
    "ReadResult",
    "RepoSource",
    "ResourceMap",
    "SegmentAnalysis",
    "Symbol",
    "SymbolLookup",
]
