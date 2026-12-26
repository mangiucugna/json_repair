# Repository guidance

## Workflow
- Use `.venv` via `uv run`; install development dependencies with `uv sync --group dev` and update `uv.lock` when dependencies change.
- For code changes, run `uv run pytest` and `pre-commit run --all-files`. Skip pre-commit for Markdown-only changes unless requested. If hooks update files, retain and restage those updates in commit flows.
- Keep Ruff `ANN401` disabled; use mypy. Keep CI's `ruff format` aligned with the Python-only pre-commit hook.
- Keep Pyrefly in the `typecheck` dependency group. Its project-wide CI check also needs the `test` and `schema` groups. Keep the repository root on its search path for repository-relative test imports, and exclude the FastAPI example because it requires a separate install.
- When consolidating tests, preserve coverage across stdlib fast paths, forced repair, schema modes, and file buffering. CI's Python-version matrix runs only `tests/test_json_repair.py`; moving its cases elsewhere changes matrix coverage.
- The docs API tests require Flask and Flask-CORS, and the overload-inference tests require mypy. Full-suite CI needs the `test`, `schema`, and `typecheck` groups; missing test dependencies should fail collection rather than silently skip these modules.
- Keep Python 3.10 support best effort without expanding CI, adding compatibility work, or targeting it with tooling. Retain performance tests and dependency-update hooks in normal pre-commit runs.
- Keep `README.zh.md` aligned with `README.md` when behavior or contributor guidance changes. `README.md` is the PyPI description; avoid relative links. Store demo share state in the URL hash.
- For releases, align `pyproject.toml` and `CITATION.cff`, use semantic versioning, and run `uvx twine check dist/*` after building. Preserve sdist test exclusion and the `json_repair` package-data key for `py.typed`.

## Parser and schema contracts
- JSON repair is heuristic: aim to recover common malformed inputs, not every possible input at any cost. Some inputs are too ambiguous or damaged to recover reliably; weigh new repairs against false positives, performance, and complexity.
- Preserve standard-library behavior for valid JSON, including in strict mode; `skip_json_loads=True` explicitly opts out. `load(fd)` starts at the descriptor's current position.
- Preserve the parser's logging no-op when logging is disabled to avoid branching at each log call.
- Keep repair heuristics conservative in strict mode and log automatic corrections. Preserve malformed-input behavior and context lifetimes when refactoring; use existing regression tests to cover specific cases.
- Treat comments as whitespace at structural value boundaries; consuming trivia must not continue top-level parsing. Keep one shared output-finalization path in `repair_json`.
- Apply schema repair and validation to valid and invalid inputs, with dispatch centralized in `JSONParser.parse_json(schema, path)`. Preserve accepted Pydantic field names and explicit-alias precedence.
- Share tuple schema mapping between parsing and repair: `prefixItems` is positional and `items` constrains the tail; preserve legacy `items`/`additionalItems` behavior. Retain root resolver scope for detached schema branches and schema identity for validator caching.
- Normalize only schema-bearing locations; preserve literal values in keywords such as `const`, `enum`, `default`, and `examples`. Validate schema definitions before repair and keep repeated validation efficient.
- Treat schemas as untrusted: limit recursion or raise controlled `ValueError`; never execute user-supplied `patternProperties` regexes. Normalize top-level `RecursionError` to `ValueError`.
- Schema repair modes are `standard` and opt-in `salvage`. Salvage requires strong structural evidence, never infers semantic property renames, and may select the first schema-valid sequential fragment but not an item from an actual top-level array.
- Guard against repeated string lookahead scans on long malformed inputs; test meaningful performance regressions when changing that code.

## Instructions for Code Reviewer

- Use the same evidence standard for internal and external reports, whether written by people or agents. Check the README, existing tests, and prior issues or advisories before agreeing with a report or filing a new one. Verify the claim through a supported public entry point on the reported version and check whether it still applies to current `main`. For a PR finding, compare base and head under the same conditions and report defects introduced or made worse by the diff.
- Identify the parser path and options that matter. Compare the default `json.loads` fast path with forced repair (`skip_json_loads=True`) and include strict or schema mode when relevant. Show the expected and actual behavior and why that expectation follows from a documented contract, a regression, or clear structural evidence in malformed input. Check existing heuristic coverage before suggesting a change to an ambiguous repair.
- For an advisory, identify the affected versions, who controls the input (JSON text, schema, or filename), the reachable entry point, the boundary crossed, and the demonstrated impact. Distinguish the package, CLI, demo, and downstream integrations. `from_file()` is designed to open a caller-supplied path. A path traversal claim needs a reachable bypass of an intended path restriction. An exception in one call or a CLI exit alone does not establish a worker crash or service outage.
- Callers are ultimately responsible for the inputs they pass to `json_repair`. Applications own their input policy, including validation, size limits, timeouts, and exception handling. The library owns its documented parsing and repair behavior. Attribute missing application safeguards to the application.
- Million-character documents are legitimate inputs. Treat work proportional to input size as ordinary processing cost. For performance claims, measure several input sizes and report absolute cost alongside growth. For a library denial-of-service claim, identify a concrete library defect and show its availability impact at a reachable trust boundary. Treat a verified slowdown or recoverable failure as a performance or robustness issue when no security impact is established.
- Keep reviews to actionable findings with a code location, triggering conditions, and a concrete consequence. Omit naming, formatting, equivalent rewrites, speculative abstractions, and requests for tests that would cover no identified gap. Combine findings with the same root cause. Say there are no actionable findings when nothing clears that bar, and label any material verification gaps explicitly.
