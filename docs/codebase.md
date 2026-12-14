# Codebase intelligence

`mt_code.codebase` is a read-only code-intelligence package, imported from
Monat commit `b45b0ad`. Callers use `CodebaseService` as the facade
(`codebase/__init__.py`). It never writes inside the analysed root.
Indexes, summaries, events, and the resource map live under
`~/.mt-code/codebase/<root-name>-<sha12>/` (override with `MT_CODE_DIR`
or a settings `storage_dir`). `MONAT_CODEBASE_DIR` is still accepted.

Storage must resolve **outside** the source root; the constructor raises
otherwise.

Indexing, search, and deterministic maps run with no model. Pass a model
to `CodebaseService`, or set `MT_CODE_LLM_MODEL`, to enable summaries and
`ask`. `seed_llm_enabled` defaults to false, so `mt-code code seed` stays
offline unless a caller turns that flag on.

Python indexing works without extras. `pip install mt-code[codebase]` adds
tree-sitter, grep-ast, and watchfiles for other languages and evented
watching.

Runnable examples and a usage guide are in [`examples/`](../examples/README.md).

## CodebaseService

| Method | Purpose |
|--------|---------|
| `seed(force=False)` | Index + docs digest + file/dir summaries + architecture + resource map |
| `refresh(resummarize=True)` | Re-index; optionally rebuild the map if anything changed |
| `watch(...)` | Async iterator of `ChangeSet` (debounce default 1500 ms) |
| `resource_map()` | Cached `ResourceMap` or `None` |
| `features()` | Compact dict: languages, entry points, roles, coverage |
| `relevant_code(query, k=10)` | Ranked definition `CodeRef`s |
| `repo_map(focus_terms, focus_paths, max_tokens)` | PageRank-style outline string |
| `read_file` / `read_lines` / `read_until` / `read_from` / `read_symbol` / `outline` / `context_view` | Guarded reads with line refs |
| `search_text` | Regex over eligible files |
| `find_symbol` / `find_references` / `callers` / `callees` | Symbol graph |
| `summarize(paths)` | Summarize files the seed skipped |
| `analyse(refs, question)` | Segment Q&A; claims must cite resolving refs |
| `events(...)` | Seed / refresh / analysis log |
| `close()` | Close the SQLite index |

`resolve_ref` accepts `CodeRef`, `path`, `path#L10-L20`, `path:10-20`, or
`path::Symbol`.

## Resource map and system map

`ResourceMap` (stored as `resource_map.json` + `resource_map.md` next to
`index.sqlite`):

- `snapshot` — id, root, file count, optional git head
- `brief` — purpose, claimed components, frameworks, run commands
- `architecture` — overview, components, entrypoints, trust boundaries,
  open questions
- `files` / `directories` — summaries with roles
- `entrypoints` — detected kinds (`http_route`, `agent_tool`,
  `console_script`, …)
- `coverage` — summarized / cached / fallback / skipped / failed counts

`SystemMap` still lives in Monat. This package stops at `ResourceMap`.

## Settings

`CodebaseSettings.from_env()` / `with_overrides`:

| Field | Default |
|-------|---------|
| `storage_dir` | `~/.mt-code/codebase` or `MT_CODE_DIR` |
| `max_file_bytes` | 256 KiB (larger files are listed, never read) |
| `max_prompt_source_bytes` | 64 KiB |
| `max_read_lines` | 400 |
| `max_search_hits` | 50 |
| `max_seed_files` | 150 (`MT_CODE_MAX_SEED_FILES`) |
| `max_seed_tokens` | 400000 (`MT_CODE_MAX_SEED_TOKENS`) |
| `max_seed_dirs` | 60 |
| `concurrency` | 4 (`MT_CODE_CONCURRENCY`) |
| `max_doc_files` | 8 |
| `max_docs_chars` | 24000 |
| `max_tree_entries` | 300 |
| `repo_map_tokens` | 1024 |
| `llm_timeout_s` | 120 (`MT_CODE_LLM_TIMEOUT_S`) |
| `poll_interval_s` | 2.0 (watch fallback) |

LLM summaries are cached by `(source hash, model id, prompt version)`.
A failed model call uses the deterministic summary for that file.

Access is confined by `PathGuard`: repository-relative paths only,
eligible files only, no writes to the source tree.

## `mt-code` CLI

Confirms before sending source to a model unless `--yes`. Commands that
only read the index run with no model configured.

```
mt-code code seed PATH [--model provider:model] [--force] [--out map.md] [--max-files N] [-y]
mt-code code refresh PATH [--resummarize/--no-resummarize] [--json]
mt-code code watch PATH [--debounce-ms 1500]
mt-code code read PATH FILE [--lines START:END] [--until N] [--from N] [--symbol …] [--outline] [--context 10,20]
mt-code code search PATH PATTERN [--glob 'src/**/*.py'] [-i]
mt-code code symbols PATH NAME
mt-code code refs PATH SYMBOL [--callees]
mt-code code map PATH [--focus TERM] [--focus-path FILE] [--tokens 1024]
mt-code code ask PATH -r REF QUESTION
mt-code code summarize PATH FILE…
mt-code code events PATH
mt-code code features PATH
```

`--model` accepts `openai:name`. With no flag, the CLI uses
`MT_CODE_LLM_MODEL` when it is set. `MONAT_LLM_MODEL` is still accepted.

## Tools

`build_codebase_tools(service)` binds `CodebaseService` methods on **one**
service (not a global registry). `code_analyse` uses the chat model already
on that service:

`code_read_lines`, `code_read_symbol`, `code_context_view`, `code_outline`,
`code_search`, `code_find_references`, `code_repo_map`, `code_relevant`,
`code_analyse`.

Errors become `{"error": …}` rather than raising into the tool caller.

## Prompts

Registry names: `codebase/docs_digest`, `codebase/file_summary`,
`codebase/directory_summary`, `codebase/architecture`,
`codebase/segment_analysis`.
