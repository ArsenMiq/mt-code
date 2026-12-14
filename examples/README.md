# mt-code examples

Six small scripts that show how to use `mt-code` from Python. Each one is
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
| [03_ask.py](03_ask.py) | Ask about specific code and get cited claims | yes |
| [04_search_and_outline.py](04_search_and_outline.py) | Search, ranked definitions, outline, repository map | no |
| [05_watch_changes.py](05_watch_changes.py) | Keep the index up to date as files change | no |
| [06_agent_tools.py](06_agent_tools.py) | Call the read-only tools an agent would use | no |

### 01 · Seed a resource map

Start here on an unfamiliar repository. It prints the purpose found in the docs,
run commands, entry points, and the path of the Markdown map.

```bash
python examples/01_seed_map.py --root /path/to/repo
python examples/01_seed_map.py --root /path/to/repo --summarize --model openai:gpt-4o-mini
```

`--summarize` sends source code to the model. The script asks first; `--yes`
skips the question.

CLI: `mt-code code seed /path/to/repo`

### 02 · Follow a symbol

```bash
python examples/02_follow_symbol.py SomeName --root /path/to/repo
python examples/02_follow_symbol.py src/pkg/module.py::Class.method --root /path/to/repo
```

A symbol is a name, `Class.method`, or `path::Name` with the path relative to
the repository root.

CLI: `mt-code code symbols`, `mt-code code read --symbol`, `mt-code code refs`

### 03 · Ask about code

```bash
python examples/03_ask.py "What can raise here?" --root /path/to/repo --ref src/a.py::load
```

`--ref` can be repeated and accepts these forms:

- `path::Symbol`
- `path#L10-L20`
- `path:10-20`
- `path` (the whole file)

The script sends source code to the model and asks first; `--yes` skips the
question. It exits with status 1 if the model gives no usable answer.

CLI: `mt-code code ask /path/to/repo -r src/a.py::load "What can raise here?"`

### 04 · Search and outline

```bash
python examples/04_search_and_outline.py retry --root /path/to/repo
```

Use `--file` to choose which file is outlined. If the term appears nowhere, the
script says so and exits with status 1.

CLI: `mt-code code search`, `mt-code code read PATH FILE --outline`, `mt-code code map --focus`

### 05 · Watch for changes

```bash
python examples/05_watch_changes.py --root /path/to/repo
```

Edit a file in that repository and its path is printed. Press Ctrl+C to stop, or
pass `--seconds`.

CLI: `mt-code code watch /path/to/repo`

### 06 · Agent tools

```bash
python examples/06_agent_tools.py SomeName --root /path/to/repo
```

`build_codebase_tools(service)` returns tools bound to one repository. Call them
with `invoke(arguments)`, or `await ainvoke(arguments)` for `code_analyse`.

## Using a model

Any OpenAI-compatible endpoint works. For OpenAI:

```bash
export OPENAI_API_KEY=your-key
export MT_CODE_LLM_MODEL=openai:gpt-4o-mini
```

For a local server such as Ollama or vLLM, also set the base URL, including
`/v1`:

```bash
export MT_CODE_LLM_BASE_URL=http://localhost:11434/v1
export MT_CODE_LLM_MODEL=openai:llama3.2
```

`MT_CODE_LLM_API_KEY` takes precedence over `OPENAI_API_KEY`.

## Troubleshooting

| Message | What to do |
| --- | --- |
| `No module named 'mt_code'` | Activate the virtual environment and run `pip install -e .` |
| `No chat model configured` | Set `MT_CODE_LLM_MODEL` or pass `--model` |
| `The model gave no usable answer (http_error: HTTP 401 ...)` | Check the API key |
| `The model gave no usable answer (unreachable ...)` | Check `MT_CODE_LLM_BASE_URL` and that the server is running |
| `Cancelled; nothing was sent` | Answer `y`, or pass `--yes` when there is no terminal |
| `No definition named ...` | Check the spelling, or search with `04_search_and_outline.py` |
