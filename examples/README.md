# mt-code examples

Nine small scripts that show how to use `mt-code` from Python. Each one is
standalone, so you can read it top to bottom and use it as a starting point.

## Setup

You need Python 3.13 or 3.14. From the repository root:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
```

`pip install -e ".[codebase]"` adds Tree-sitter parsing for languages other than
Python, and filesystem events for watching.

## Quick start

```bash
python examples/02_follow_symbol.py
```

```text
1 definition(s) for 'SupportAgent.answer':
  method     SupportAgent.answer  src/sample_app/agent.py#L12-L17

src/sample_app/agent.py#L12-L17
12 |     def answer(self, message: str) -> str:
13 |         text = normalize(message)
...

references:
  chat  src/sample_app/api.py#L18  [resolved]
```

With no arguments the scripts read the bundled sample app in
`tests/fixtures/codebase/sample_app`, so run them from inside this repository.
To use your own code, pass `--root /path/to/repo`. Every script accepts
`--help`, and `--verbose` to show logs.

Index state is written under `~/.mt-code/codebase` (override with `MT_CODE_DIR`).
Nothing is written inside the repository you analyse.

## Scripts

| Script | What it shows | Model |
| --- | --- | --- |
| [01_seed_map.py](01_seed_map.py) | Index a repository and print its resource map | optional |
| [02_follow_symbol.py](02_follow_symbol.py) | Find a definition, read it, list its references | no |
| [03_ask.py](03_ask.py) | Ask about a repository or specific code, with cited claims | yes |
| [04_search_and_outline.py](04_search_and_outline.py) | Search, ranked definitions, outline, repository map | no |
| [05_watch_changes.py](05_watch_changes.py) | Keep the index up to date as files change | no |
| [06_agent_tools.py](06_agent_tools.py) | Call the read-only tools an agent would use | no |
| [07_analyze.py](07_analyze.py) | Describe a whole repository: architecture, workflow, files | yes |
| [08_diagnose.py](08_diagnose.py) | Review risky code and list likely problems | yes, except `--dry-run` |
| [09_embed.py](09_embed.py) | Use your own model, prompts, storage, and logs | no, a stand-in |

### 01 · Seed a resource map

Start here on an unfamiliar repository. It prints the purpose found in the docs,
run commands, entry points, and the path of the Markdown map.

```bash
python examples/01_seed_map.py --root /path/to/repo
python examples/01_seed_map.py --root /path/to/repo --summarize --model openai:gpt-4o-mini
```

`--summarize` sends source code to the model. The script asks first; `--yes`
skips the question.

CLI: `mt-code analyze /path/to/repo --offline`

### 02 · Follow a symbol

```bash
python examples/02_follow_symbol.py SomeName --root /path/to/repo
python examples/02_follow_symbol.py src/pkg/module.py::Class.method --root /path/to/repo
```

A symbol is a name, `Class.method`, or `path::Name` with the path relative to
the repository root.

CLI: `mt-code symbols`, `mt-code read --symbol`, `mt-code refs`

### 03 · Ask about code

```bash
python examples/03_ask.py "Where are orders validated?" --root /path/to/repo
python examples/03_ask.py "What can raise here?" --root /path/to/repo --ref src/a.py::load
```

Without `--ref`, the most relevant definitions and the README are read. `--ref`
limits the question to the code you name. It can be repeated and accepts these forms:

- `path::Symbol`
- `path#L10-L20`
- `path:10-20`
- `path` (the whole file)

The script sends source code to the model and asks first; `--yes` skips the
question. It exits with status 1 if the model gives no usable answer.

CLI: `mt-code ask /path/to/repo "Where are orders validated?"`, with `-r` for `--ref`

### 04 · Search and outline

```bash
python examples/04_search_and_outline.py retry --root /path/to/repo
```

Use `--file` to choose which file is outlined. If the term appears nowhere, the
script says so and exits with status 1.

CLI: `mt-code search`, `mt-code read PATH FILE --outline`, `mt-code map --focus`

### 05 · Watch for changes

```bash
python examples/05_watch_changes.py --root /path/to/repo
```

Edit a file in that repository and its path is printed. Press Ctrl+C to stop, or
pass `--seconds`.

CLI: `mt-code watch /path/to/repo`

### 06 · Agent tools

```bash
python examples/06_agent_tools.py SomeName --root /path/to/repo
```

`build_codebase_tools(service)` returns tools bound to one repository. Call them
with `invoke(arguments)`, or `await ainvoke(arguments)` for `code_analyse`.

### 07 · Analyze a repository

```bash
python examples/07_analyze.py --root /path/to/repo --max-files 40
```

Prints how much would be sent and asks, then prints the overview, components, main
workflow, and any security notes. It goes further than `01 --summarize`, which
prints only the brief and counts. Running it again sends only what changed.

CLI: `mt-code analyze /path/to/repo`

### 08 · Diagnose a repository

```bash
python examples/08_diagnose.py --root /path/to/repo --dry-run
python examples/08_diagnose.py --root /path/to/repo --max-areas 5
```

`--dry-run` lists the files that would be reviewed and why, without a model. Check
each finding before acting on it: the cited lines are real, the judgement is a model's.

CLI: `mt-code diagnose /path/to/repo`

### 09 · Embed in your application

```bash
python examples/09_embed.py
```

Shows the four things a host application usually supplies: a model object, prompts,
a storage directory, and logging. It also asks a custom question validated by your
own Pydantic model. A stand-in model gives canned replies, so it needs no key.

Reference: [Embedding in another application](../docs/codebase.md#embedding-in-another-application)

## Using a model

For OpenAI:

```bash
export OPENAI_API_KEY=your-key
export LLM_MODEL=openai:gpt-4o-mini
```

For Claude:

```bash
export ANTHROPIC_API_KEY=your-key
export LLM_MODEL=anthropic:claude-opus-5-6
```

For a local server such as Ollama or vLLM, also set the base URL, including
`/v1`:

```bash
export LLM_BASE_URL=http://localhost:11434/v1
export LLM_MODEL=openai:llama3.2
```

`LLM_API_KEY` takes precedence over both provider keys, which are sent only to their
own provider; a server set with `LLM_BASE_URL` that needs a key gets `LLM_API_KEY`. Each `LLM_*` variable also has
a longer form, such as `MT_CODE_LLM_MODEL`, which wins when both are set.

## Troubleshooting

| Message | What to do |
| --- | --- |
| `No module named 'mt_code'` | Activate the virtual environment and run `pip install -e .` |
| `No chat model configured` | Set `LLM_MODEL` or pass `--model` |
| `The model gave no usable answer (http_error: HTTP 401 ...)` | Check the API key |
| `The model gave no usable answer (unreachable ...)` | Check `LLM_BASE_URL` and that the server is running |
| `Cancelled; nothing was sent` | Answer `y`, or pass `--yes` when there is no terminal |
| `No definition named ...` | Check the spelling, or search with `04_search_and_outline.py` |
