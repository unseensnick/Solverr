---
alwaysApply: true
---

# Tool output

Docker builds, container logs and page HTML print far more than anyone reads, and every line an agent
reads costs context and usage. Send the full output to a file, read the part that answers the question,
and open the rest only when that part is not enough. This binds every agent working here, Claude and
Codex alike.

## Docker

- Redirect a build to a file and read the verdict from its tail. Open the whole log only when the last
  lines do not explain a failure.
- Never stream `docker logs` without a bound. Use `--since` or `--tail`, and filter for the request.
- With `LOG_LEVEL=debug` the log holds page bodies, so always filter it.

## Solverr responses

- `solution.response` is a whole page and `solution.screenshot` is base64. Print the status, engine,
  title, body length and cookie names, never the raw JSON.

## Tests

- Run the module the change touches while iterating, and the whole browser-free suite once before
  finishing. Read a failing test's own block rather than the whole run.

## Reading the codebase

- An audit across many modules goes to read-only subagents, one area each, returning `file:line`
  findings rather than whole files.
- Never read the vendored `src/undetected_chromedriver/` whole, or anything under `.venv/`. Grep it.
- `docs/dev/upstream-sync.md` and `CHANGELOG.md` are long records: Grep for the row or heading you need.
