"""Read-only code analysis: index, search, map, and question a repository.

The names below are the supported API; other modules may change without notice.
"""

from mt_code.codebase import (
    AnalysisError,
    Claim,
    CodeAccessError,
    CodebaseService,
    CodebaseSettings,
    CodeRef,
    DiagnosisReport,
    EntryPoint,
    Finding,
    ResourceMap,
    SegmentAnalysis,
    build_codebase_tools,
    collect_docs,
    detect_entrypoints,
    invoke_structured,
    model_id,
)
from mt_code.llm import (
    CODEBASE_PROMPTS,
    DEFAULT_PROMPTS,
    Chat,
    PromptSource,
    PromptTemplate,
    StopAnalysis,
    build_chat,
)

__all__ = [
    "CODEBASE_PROMPTS",
    "DEFAULT_PROMPTS",
    "AnalysisError",
    "Chat",
    "Claim",
    "CodeAccessError",
    "CodeRef",
    "CodebaseService",
    "CodebaseSettings",
    "DiagnosisReport",
    "EntryPoint",
    "Finding",
    "PromptSource",
    "PromptTemplate",
    "ResourceMap",
    "SegmentAnalysis",
    "StopAnalysis",
    "build_chat",
    "build_codebase_tools",
    "collect_docs",
    "detect_entrypoints",
    "invoke_structured",
    "model_id",
]
