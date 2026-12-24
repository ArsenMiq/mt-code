"""Codebase intelligence: seed a resource map, read code on demand, analyse, monitor.

``CodebaseService`` is the only entry point other packages should use.
"""

from mt_code.codebase.access.guard import CodeAccessError
from mt_code.codebase.analysis.docs_digest import collect_docs
from mt_code.codebase.analysis.invoke import AnalysisError, invoke_structured, model_id
from mt_code.codebase.graph.entrypoints import detect_entrypoints
from mt_code.codebase.models import (
    ArchitectureSummary,
    CallEdge,
    ChangeSet,
    Claim,
    CodeRef,
    DiagnosisReport,
    EntryPoint,
    FileSummary,
    Finding,
    ProjectBrief,
    ReadResult,
    ResourceMap,
    SearchHit,
    SegmentAnalysis,
    Symbol,
    SymbolLookup,
)
from mt_code.codebase.service import CodebaseService
from mt_code.codebase.settings import CodebaseSettings
from mt_code.codebase.sources import LocalDirSource, RepoSource
from mt_code.codebase.tools import build_codebase_tools

__all__ = [
    "AnalysisError",
    "ArchitectureSummary",
    "CallEdge",
    "ChangeSet",
    "Claim",
    "CodeAccessError",
    "CodeRef",
    "CodebaseService",
    "CodebaseSettings",
    "DiagnosisReport",
    "EntryPoint",
    "FileSummary",
    "Finding",
    "LocalDirSource",
    "ProjectBrief",
    "ReadResult",
    "RepoSource",
    "ResourceMap",
    "SearchHit",
    "SegmentAnalysis",
    "Symbol",
    "SymbolLookup",
    "build_codebase_tools",
    "collect_docs",
    "detect_entrypoints",
    "invoke_structured",
    "model_id",
]
