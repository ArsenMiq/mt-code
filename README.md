# mt-code

Read-only code analysis split out of Monat. The analyzer indexes a local checkout, searches symbols and references, and builds a resource map. State is written outside the source tree. A chat model is optional and is used only for summaries and cited questions.

This tree was imported from Monat commit `b45b0adf892465428cc3174e0d10a650e1df809c`. The file list is in `docs/IMPORT_FILES.txt`. Monat itself was not modified. Hunt, experiment replay, and probe planning stayed in Monat.

```bash
pip install -e ".[dev]"
mt-code code seed /path/to/repo
mt-code code symbols /path/to/repo SomeName
```

Python indexing works without extra packages. `pip install mt-code[codebase]` adds Tree-sitter parsing and file watching.

[`examples/`](examples/README.md) has a short guide and runnable scripts for seeding a map, following symbols, asking cited questions, searching, watching, and agent tools.

The `*-tags.scm` queries under `src/mt_code/codebase/index/queries/` are Apache-2.0, as recorded in that directory's `NOTICE`. The rest of this package is MIT.
