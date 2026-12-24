# mt-code

Understand a code repository without changing it. `mt-code` indexes a local
checkout, then answers three questions about it with the chat model you choose:

- **What is this?** `analyze` describes its purpose, architecture, files, and entry points.
- **What is wrong with it?** `diagnose` reviews the riskiest code and reports likely problems.
- **How does this work?** `ask` answers a question about it.

Every finding, and every claim listed under an answer, cites the file and lines
it is about. Search, symbol lookup, and an outline of the repository work offline,
with no model at all.

With a model, `analyze` and `diagnose` also have it summarize the report and
decide what you read first. Citations, findings, and counts are printed by
mt-code itself. Without a model, or without a usable reply, reports use a fixed
layout.

Use it from the command line or as a Python library.

## Install

You need Python 3.13 or 3.14.

```bash
git clone https://github.com/ArsenMiq/mt-code.git
cd mt-code
python -m venv .venv
source .venv/bin/activate
pip install -e ".[codebase]"
```

The `codebase` extra reads functions and classes in languages other than Python,
such as TypeScript, Go, Java, and Rust. Without it, only Python gets symbols;
other files can still be searched, read, and summarized.

Models are reached through [LiteLLM](https://docs.litellm.ai/), pinned to one
version because two PyPI releases of it (1.82.7 and 1.82.8) carried malicious
code. To install exactly the tested files, with their hashes, on macOS arm64 with
Python 3.14 (needs pip 26.1 or newer):

```bash
pip install -r pylock.toml
```

```bash
pip install --no-deps -e .
```

## Quick start

Choose a model and give its key:

```bash
export LLM_MODEL=openai:gpt-4o-mini
export OPENAI_API_KEY=your-key
```

Then point it at a repository:

```bash
mt-code analyze /path/to/repo
mt-code diagnose /path/to/repo
mt-code ask /path/to/repo "Where is user input validated?"
```

Each command asks before it sends any code. To try it without a model:

```bash
mt-code analyze /path/to/repo --offline
```

## Choosing a model

| Provider | `LLM_MODEL` | Also set |
| --- | --- | --- |
| OpenAI | `openai:gpt-4o-mini` | `OPENAI_API_KEY` |
| Claude | `anthropic:claude-opus-5-6` | `ANTHROPIC_API_KEY` |
| Ollama, vLLM, or another OpenAI-compatible server | `openai:llama3.2` | `LLM_BASE_URL=http://localhost:11434/v1` |
| Any other [LiteLLM provider](https://docs.litellm.ai/docs/providers) | `provider:model` | that provider's key variable |

`--model` overrides `LLM_MODEL` for one command.

`OPENAI_API_KEY` and `ANTHROPIC_API_KEY` are sent only to their own provider. If
`LLM_BASE_URL` points to another server that needs a key, set `LLM_API_KEY`.

| Variable | Meaning |
| --- | --- |
| `LLM_MODEL` | Default model, as `provider:name` |
| `LLM_PROVIDER` | Provider when `LLM_MODEL` has no prefix; `openai` by default |
| `LLM_API_KEY` | Key for the configured server, used before `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` |
| `LLM_BASE_URL` | Server address |
| `LLM_TIMEOUT_S` | Seconds to wait for each reply: 120 by default, `0` for no limit |

If other tools on your machine also read `LLM_*`, use the longer names, such as
`MT_CODE_LLM_MODEL`. They win when both are set.

## Commands

| Command | What it does | Model |
| --- | --- | --- |
| `analyze PATH` | Describe the repository and write a full report | yes, or `--offline` |
| `diagnose PATH` | Review the riskiest files and report likely problems | yes |
| `ask PATH "QUESTION"` | Answer a question; `-r src/a.py::load` limits it to that code | yes |
| `summarize PATH FILE…` | Summarize specific files | yes |
| `refresh PATH` | Update the index and report after changes | optional |
| `watch PATH` | Do the same whenever a file changes | optional |
| `map PATH` | Outline of the most important code | no |
| `search PATH PATTERN` | Search with a regular expression | no |
| `symbols PATH NAME` | Find where something is defined | no |
| `refs PATH NAME` | Find where it is used, or what it calls with `--callees` | no |
| `read PATH FILE` | Read a file, a line range, a symbol, or an outline | no |
| `features PATH` | Languages, entry points, and coverage as JSON | no |
| `events PATH` | Log of past runs | no |

Run `mt-code COMMAND --help` for every option. These are the most useful:

| Option | Effect |
| --- | --- |
| `--yes` | Do not ask before sending code, for scripts |
| `--json` | Print the full result as JSON |
| `--format md\|json\|mermaid` | Print the report in that format (`analyze`, `diagnose`) |
| `--out FILE` | Also save the report here, as `--format` says or Markdown |
| `--max-files N`, `--max-areas N` | Send less (`analyze`, `diagnose`) |

Add `-v` before the command, as in `mt-code -v analyze …`, to see progress.

### Reading a diagnosis

`diagnose` reviews 12 files by default. It starts with entry points such as HTTP
routes, sensitive calls such as shell and SQL, and hard-coded credentials. Each
finding has a severity, a confidence, the lines it is about, and a suggested fix.

Findings are a model's opinion. The cited lines are real, but check each finding
before acting on it. The report lists which files were reviewed; code outside
that list was not looked at. Run `analyze` first to give it better context.

## What is read, stored, and sent

- **Your repository is never modified.** Reports and the index are kept in
  `~/.mt-code/codebase`. Set `MT_CODE_DIR` to move them.
- **Some files are never read:** anything in the root `.gitignore`, `.env` files,
  keys, databases, binaries, and files over 256 KB.
- **Code goes only to the model you configure,** and only after you agree.
  `analyze` and `diagnose` first show roughly how much will be sent.
- **Credentials found in other files are masked** before sending. This matches
  common patterns and can miss some, so do not rely on it for a repository you
  are not allowed to share.
- **Results are cached.** Running `analyze` again sends only what changed.
  Running offline keeps the model's text for code that has not changed.

## Use it from Python

```python
import asyncio

from mt_code import CodebaseService, build_chat


async def main() -> None:
    with CodebaseService("/path/to/repo", build_chat("openai:gpt-4o-mini")) as service:
        analysis = await service.ask("Where is user input validated?")
        print(analysis.answer)
        for claim in analysis.claims:
            print("-", claim.statement, [ref.label() for ref in claim.refs])

        report = await service.diagnose()
        for finding in report.findings:
            print(finding.severity, finding.title, finding.refs[0].label())


asyncio.run(main())
```

The library does not ask before sending code; that is up to your application. It
also works with your own model object, prompts, storage, and logging. See
[09_embed.py](examples/09_embed.py) and
[Embedding in another application](docs/codebase.md#embedding-in-another-application).

## Troubleshooting

| Message | What to do |
| --- | --- |
| `This command needs a model` | Set `LLM_MODEL` or pass `--model` |
| `The model … is not usable (http_error): HTTP 401 …` | Check the API key |
| `The model … is not usable (unreachable) …` | Check `LLM_BASE_URL` and that the server is running |
| `The model gave no usable answer (timed out …)` | Raise `LLM_TIMEOUT_S`; local models can be slow |
| `Aborted.` in a script | Add `--yes`; there is no terminal to ask in |
| No symbols found in non-Python code | Install the `codebase` extra |

Commands exit with status 1 when the model gives nothing usable.

## More

- [Examples](examples/README.md): nine short scripts to start from
- [Reference](docs/codebase.md): Python API, settings, and command options

## License

MIT. The `*-tags.scm` queries in `src/mt_code/codebase/index/queries/` are
Apache-2.0; see the `NOTICE` there.
