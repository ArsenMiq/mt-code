# Codebase intelligence

`mt_code.codebase` is a read-only code-intelligence package. Callers use `CodebaseService` as the facade
(`codebase/__init__.py`). It never writes inside the analysed root.
Indexes, summaries, events, and the resource map live under
`~/.mt-code/codebase/<root-name>-<sha12>/` (override with `MT_CODE_DIR`
or a settings `storage_dir`). `MONAT_CODEBASE_DIR` is still accepted.

Storage must resolve **outside** the source root; the constructor raises
otherwise.

Indexing, search, and deterministic maps run with no model. Pass a model
to `CodebaseService` to enable `ask`, `diagnose` and `summarize`. From
Python, `seed()` uses it whenever one is set: `seed_llm_enabled` defaults to
true (`MT_CODE_SEED_LLM=false` turns it off for a structural, model-free map).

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
| `relevant_code(query, k=10)` | Ranked definition `CodeRef`s, plus up to `k // 2` line windows of docs, data and config files whose text or stated entities match |
| `repo_map(focus_terms, focus_paths, max_tokens)` | PageRank-style outline string |
| `read_file` / `read_lines` / `read_until` / `read_from` / `read_symbol` / `outline` / `context_view` | Guarded reads with line refs |
| `search_text` | Regex over eligible files |
| `find_symbol` / `find_references` / `callers` / `callees` | Symbol graph |
| `ask(question, k=8)` | Answer from the most relevant code and the README |
| `diagnose(areas=None)` | Review risky code; returns a `DiagnosisReport` with cited findings |
| `diagnosis_areas(limit)` / `estimate_seed()` | What `diagnose` / `seed` would send; no model calls |
| `summarize(paths)` | Summarize files the seed skipped, code or not |
| `analyse(refs, question, follow_ups=1)` | Segment Q&A; claims must cite resolving refs. A low-confidence answer (< 0.6) is asked once more with the code it named to read next |
| `events(...)` | Seed / refresh / analysis log |
| `close()` | Close the SQLite index |

`resolve_ref` accepts `CodeRef`, `path`, `path#L10-L20`, `path:10-20`, or
`path::Symbol`.

## Resource map and system map

`ResourceMap` (stored as `resource_map.json` + `resource_map.md` next to
`index.sqlite`). The seed reads docs, data and config files first, each in
full (or as a line-numbered outline above `max_data_prompt_bytes`), then
writes the brief from them and the docs, then summarises code with the data
files tied to each one, then the architecture, then the aspects:

- `snapshot` — id, root, file count, optional git head
- `brief` — purpose, claimed components, frameworks, run commands
- `architecture` — overview, components, entrypoints, main workflow, trust
  boundaries (`boundaries` with refs; `trust_boundaries` keeps the plain
  descriptions), `data_assets` with refs, open questions
- `files` / `directories` — summaries with roles; docs, data and config files
  also carry `entities` and `facts` (each citing lines) and `relates_to`
- `aspects` — sections the model chose for this repository (`name`,
  `definition`, `items` each citing refs); items without a resolvable ref are
  dropped, and the map has none if the model gave nothing usable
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
| `max_seed_tokens` | 400000 (`MT_CODE_MAX_SEED_TOKENS`), shared by data and code files |
| `max_seed_data_files` | 100 (`MT_CODE_MAX_SEED_DATA_FILES`): docs, data and config files summarised by the model |
| `max_data_prompt_bytes` | 48 KiB; larger non-code files are sent as an outline |
| `seed_llm_enabled` | true (`MT_CODE_SEED_LLM`) |
| `max_seed_dirs` | 60 |
| `max_diagnosis_areas` | 12 |
| `concurrency` | 4 (`MT_CODE_CONCURRENCY`) |
| `max_doc_files` | 16 |
| `max_docs_chars` | 48000 |
| `max_tree_entries` | 300 |
| `repo_map_tokens` | 1024 |
| `llm_timeout_s` | 120 (`LLM_TIMEOUT_S`); applies to every model call, 0 disables it |
| `poll_interval_s` | 2.0 (watch fallback) |

LLM summaries are cached by `(source hash, model id, prompt version)`.
A failed model call uses the deterministic summary for that file.

Access is confined by `PathGuard`: repository-relative paths only,
eligible files only, no writes to the source tree.

## `mt-code` CLI

```
mt-code analyze PATH [--model M] [--offline] [--force] [--format md|json|mermaid] [--out FILE] [--max-files N] [-y] [--json]
mt-code diagnose PATH [--model M] [--max-areas 12] [--format md|json|mermaid] [--out FILE] [-y] [--json]
mt-code ask PATH QUESTION [-r REF …] [--model M] [-y] [--json]
mt-code summarize PATH FILE… [--model M] [-y]
mt-code refresh PATH [--resummarize/--no-resummarize] [--model M] [--offline] [-y] [--json]
mt-code watch PATH [--debounce-ms 1500] [--model M] [--offline] [-y]
mt-code read PATH FILE [--lines START:END] [--until N] [--from N] [--symbol …] [--outline] [--context 10,20]
mt-code search PATH PATTERN [--glob 'src/**/*.py'] [-i]
mt-code symbols PATH NAME
mt-code refs PATH SYMBOL [--callees]
mt-code map PATH [--focus TERM] [--focus-path FILE] [--tokens 1024]
mt-code events PATH
mt-code features PATH
```

`mt-code -v COMMAND …` shows progress logs. `mt-code code COMMAND …`, the
older spelling, still works, and so does `seed`: `analyze` that goes offline
when no model is configured.

- **analyze** writes the resource map: purpose, architecture, a summary per
  file, entry points. Unchanged files are cached, so a second run is cheap.
- **diagnose** reviews up to `--max-areas` files, one model call each. It
  picks files with entry points, sensitive calls (shell, SQL,
  deserialization, `eval`) or hard-coded credentials first, and includes
  code they call. Findings that do not cite the code shown are dropped. It
  uses the stored map for context, so run `analyze` first for better
  results. It is a sample of the riskiest code, not a full audit.
- **ask** picks the relevant definitions and the README itself. With `-r` it
  reads only the code you name.

An offline run reuses what a model wrote for unchanged code, and describes
changed code structurally. Any failed model call falls back the same way.
Citations must name line ranges (or a known symbol) and are cut to the lines
the model was shown.

These commands exit with status 1 when the model cannot be used or gives no
usable result. A partly successful `analyze` or `diagnose` exits 0 and says
what is missing.

### Models

Calls go through LiteLLM. `--model openai:NAME` works with OpenAI and compatible
servers (set `LLM_BASE_URL`, including `/v1`), `--model anthropic:NAME` uses
Claude, and any other LiteLLM provider works as `provider:NAME`. Rate limits,
server errors, and dropped connections are retried twice, within the call's
timeout. mt-code turns off LiteLLM's `.env` loading and its downloads at import.

| Variable | Meaning |
|----------|---------|
| `LLM_MODEL` | Default model, in the same form as `--model` |
| `LLM_PROVIDER` | Provider when `LLM_MODEL` has no prefix; `openai` by default |
| `LLM_API_KEY` | Key for the configured server; otherwise `OPENAI_API_KEY` or `ANTHROPIC_API_KEY`, which go only to their own provider (or the matching `OPENAI_BASE_URL` / `ANTHROPIC_BASE_URL`) |
| `LLM_BASE_URL` | Server address; `ANTHROPIC_BASE_URL` also works for Claude |
| `LLM_TIMEOUT_S` | Seconds per model call, default 120, `0` for no limit |

Each has a longer form, such as `MT_CODE_LLM_MODEL`, which wins when both are
set. Use it when other tools on the machine read `LLM_*` too. The older
`MONAT_LLM_*` names are still accepted, after both of these.

### What is sent

`analyze` and `diagnose` show an estimate, and every command that sends code
asks first unless you pass `--yes`. `.env`, key and other credential files
are never read. Values that look like credentials in other files are
replaced with `[MASKED SECRET]` before sending, including in agent tool results. That is pattern matching: it
can miss one, so do not rely on it for a repository you may not share.

## Reports

`mt_code.reporting.render(report, fmt, title)` turns a `ResourceMap` or a
`DiagnosisReport` into `md`, `json`, or `mermaid`, without calling a model. All
three are also saved in the storage directory. The diagrams are built from the
import graph and the report's facts, not drawn by a model.

When a report is built with a model, one more call writes its `narrative`: a
summary, and titled sections that order the facts (resource map) or group the
findings (diagnosis). Every fact and finding must be placed exactly once, or the
narrative is rejected and the fixed layout is used. The model's text cannot add
links, images, or HTML. Narratives are cached by the facts they describe.

## Tools

`build_codebase_tools(service)` binds `CodebaseService` methods on **one**
service (not a global registry). `code_analyse` uses the chat model already
on that service:

`code_read_lines`, `code_read_symbol`, `code_context_view`, `code_outline`,
`code_search`, `code_find_references`, `code_repo_map`, `code_relevant`,
`code_analyse`.

Errors become `{"error": …}` rather than raising into the tool caller.

## Prompts

Names: `codebase/docs_digest`, `codebase/file_summary`,
`codebase/directory_summary`, `codebase/architecture`,
`codebase/segment_analysis`, `codebase/diagnosis`, `codebase/report`. Their text is in `CODEBASE_PROMPTS`, keyed
without the `codebase/` prefix. A source with no `codebase/report` gets the
built-in one.

To use different prompts, pass a `PromptSource`: any object whose
`get(name)` returns something with `format()` and
`metadata["version"]`. The version is part of the summary cache key, so
change it whenever the text changes.

## Embedding in another application

Import from `mt_code`; the names in its `__all__` are the supported API.

```python
from mt_code import CodebaseService, CodebaseSettings

settings = CodebaseSettings.from_env().with_overrides({"storage_dir": "~/.myapp/code"})
with CodebaseService("/path/to/repo", my_model, settings, prompts=my_prompts) as service:
    resource_map = await service.seed()
    analysis = await service.analyse(["src/app.py::handler"], "What input is trusted?")
```

- **Model**: any object with `async ainvoke(messages, **kwargs)` returning
  an object with `.content`. Messages have `role` and `content`. A
  `model_id` attribute is used as the model name when present.
- **Stopping**: any error from your model becomes static output. To stop the
  work instead, as for a spent budget, raise a subclass of `StopAnalysis`.
- **Your own structured calls**: `invoke_structured(model, name, context,
  Schema, prompts=my_prompts, timeout_s=60)` returns a validated Pydantic
  object, or raises `AnalysisError`.
- **Logging**: records go to the `mt_code` logger and propagate to your
  handlers. The library installs no output handler, and redacts credentials
  only in the one the CLI sets up, so redact in yours. To print logs to
  stderr as the CLI does, call `mt_code.logging.configure()`.
- **Commands**: to offer the CLI inside your own Typer app, call
  `mt_code.cli.use_host(CliHost(build_model=…, settings=…, prompts=…))`, then
  `app.add_typer(mt_code.cli.code_app, name="code")`.
- **Types**: the package ships `py.typed`.
