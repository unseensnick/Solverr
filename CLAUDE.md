# Solverr

FlareSolverr fork with two solving engines and automatic fallback. Cloudflare/DDoS-GUARD bypass proxy speaking the FlareSolverr `/v1` API on port 8191. Python 3.15, `bottle` + `waitress` (synchronous WSGI). Lives alongside its two upstreams as read-only reference: `../FlareSolverr` (the Chrome engine's origin) and `../Byparr` (the Camoufox stack's origin).

## Replies

**Start every reply with `unseensnick,` on its own first line**, then continue normally. Applies to every reply in every session until the owner says to stop.

## Commands

```bash
docker compose up -d --build         # build + run (image bundles both browsers, ~2 GB)
docker logs -f solverr               # logs (set LOG_LEVEL=debug for more)
uv run --no-project --isolated --python 3.14 --with-requirements requirements.txt --with-requirements test-requirements.txt python -B -m unittest discover -s src -p 'test_*.py' -t src   # local browser-free suite, CI uses Python 3.15
bash .githooks/tests/run.sh          # the git hooks still reject what they claim to
bash .claude/hooks/tests/run-all.sh  # the Claude Code guard hooks, against their fixtures
uv run --no-project python -m compileall -q -l src src/engines   # quick compile check
```

Python only through uv; there is no system Python. `src/tests.py` is upstream's suite: it needs a real browser and live sites. Whether a page still clears a real challenge is `/live-check`, never the unit tests.

## Working approach

The global rules in `~/.claude/CLAUDE.md` (cite before you claim, state assumptions, define done and its check, stop and replan when blocked, say less) apply here; this section adds what is specific to Solverr.

- **Investigate before planning when context is thin.** For non-trivial work run `/scout`, then wait for approval of the plan before touching code.
- **Memory and `Handoff.md` are hypotheses, not facts.** A memory that names a function, file or flag is true only if it still exists in current code. When one turns out stale, surface it for pruning instead of acting on it.
- **Plan steps carry their check inline**, as `1. <step> -> verify: <check>`, so a step nothing can check is visible before it is built. A fix also owes a sweep for the same defect at its sibling sites, the other engine first.
- **Fixes and features to a 96% bar.** Report a plan only at 96% confidence or higher: grounded in the code, root cause, every sibling, both engines. Reach that bar yourself, then have one fresh Opus skeptic attack a non-trivial change before reporting. Several skeptics or a workflow are for work on proxies, credentials or the `/v1` contract, or when the owner asks.
- **Delegate wide reading, not small work.** Use a subagent for a wide multi-file investigation or genuinely independent tracks, and do what takes a handful of tool calls yourself. Lookups, web fetches and Explore searches run with `model: sonnet`; skeptics and deep-audit finders stay on Opus.
- **Clear the chat between tasks.** Every request resends the whole conversation. When a task is done (committed, its docs and CHANGELOG updated), say so and suggest `/clear`. `/session-handoff` is for stopping part way through.
- **Reply length** follows the global say-less rule. A full report is for when the owner asks for one, or for a `/scout` deliverable (format in [.claude/rules/plan-output.md](.claude/rules/plan-output.md)).

## Architecture in brief

Two engines behind one interface: `chrome` (Selenium + vendored undetected_chromedriver, the default) and `stealth` (Camoufox via invisible_playwright, on one background event-loop thread). The controller falls back between them and remembers per host which one cleared it. What both engines must do the same way lives once in the shared spine (`assembly.py`, `pipeline.py`, `budget.py`, `sessions.py`); each engine is an adapter over a clearing core derived from its upstream. Several constraints look wrong until you know what they were measured against (the coordinate Turnstile click, no `page.evaluate` against a challenge page, the second look before a challenge counts as cleared, the even `maxTimeout` split, the POST form served on the site's own origin and never submitted twice): read [.claude/rules/architecture.md](.claude/rules/architecture.md) before touching any of them. It loads on its own when you work in `src/`.

## Key decisions (WHY)

- **Fork on FlareSolverr, not Byparr.** FlareSolverr's Chrome engine already clears the target sites and has sessions, and its vendored undetected_chromedriver lets the Camoufox/Playwright stack run beside it in one Python 3.15 image.
- **Reliability is dominated by IP reputation, not the tool.** A residential proxy (`PROXY_URL`) is the biggest lever; warm-session cookie reuse is the second.
- **The consuming client keeps one shared session and never destroys it**, so the server-side reaper is what prevents leaked browsers (especially the heavier Camoufox ones).

## Where things live

- `src/flaresolverr.py`: entrypoint. Logging setup (note the `force=True`), server, reaper start.
- `src/flaresolverr_service.py`: controller. `/v1` commands, engine selection and fallback, per-host memory, session commands.
- `src/assembly.py`, `src/pipeline.py`, `src/budget.py`: the shared spine. What a response contains and in what order, the page verdict and the navigate-cookies-reload order, the solve deadline. The first two are sans-io generators (they yield what to read, the engine supplies how) because one engine is synchronous and the other asynchronous; see `.claude/rules/engine-layer.md` before reshaping them.
- `src/documents.py`: what a client gets when the answer is not a page (XML as text, any other saved file as Base64 with its type), decided once for both engines.
- `src/engines/`: `base.py` (Engine + SolveResult), `chrome_engine.py`, `stealth_engine.py`. Each is an adapter over an upstream-derived clearing core, which is the one thing the spine never takes over.
- `src/async_runtime.py`, `src/session_reaper.py`, `src/sessions.py`: stealth event loop, idle reaper, and the `SessionStore` both engines use (each holds its own instance; the lifecycle rules live once).
- `src/detection.py` (shared challenge/title/selector lists), `src/geo.py` (browser timezone and language for both engines), `src/config.py` (env, including `env_proxy`), `src/postform.py`, `src/redact.py` (what the `/v1` request and response lines, the Chrome proxy debug line and the geo warning strip before they are written), `src/dtos.py` (request DTOs plus the type validation that makes their annotations binding).
- `src/engine_fakes.py`: drives either engine browser-free from one neutral `World`, for `test_engine_conformance.py`. Imported, not collected.
- Rules always loaded: workflow, prose-style, plan-output, tool-output. The others load when a matching file is opened: code-quality (Python, shell, workflows), engine-layer (`src/`, `docs/dev/`, the pins), testing (test files), architecture, security and error-handling (`src/`). **Read engine-layer.md first when planning from scratch**, before any `src/` file is open.
- `.claude/rules/engine-layer.md`: **the law for anything touching an engine**. Write-once and its one exit, which code is upstream's and which is ours, capability slots, the pin-once ladder, and how deep the seam goes per surface.
- `.claude/rules/architecture.md`: the non-obvious architecture and its measured constraints, path-scoped to `src/`.
- `.claude/rules/workflow.md`: CHANGELOG and commit rules, merging, public-facing naming. The occasional procedures it points to are [docs/dev/release.md](docs/dev/release.md) (cutting a release) and [docs/dev/commit-checks.md](docs/dev/commit-checks.md) (every check the git hooks run). `tool-output.md`: keeping build, log and page output out of context.
- [AGENTS.md](AGENTS.md): what Codex reads first, with its hooks, review agents and skills in `.codex/` and `.agents/`. They are adapted copies of `.claude/`: change both in one commit, and keep AGENTS.md in step when a hook or a guard changes.
- `README.md` (the quick start) and `docs/*.md` (the user guides: installation, how it works, API, passthrough, configuration, language and timezone, troubleshooting): the user docs. A behavior or config change updates the matching guide. The version in `docs/api.md`'s response example moves at release-cut.
- `CONTRIBUTING.md` and `.github/pull_request_template.md`: the same standard, written for outside contributors. Keep them in step with `workflow.md`.
- `docs/dev/engine-layer-architecture.md`: the rationale behind the law. The divergence measurements against both upstreams, the target seam, the sequencing, and every ruling with the evidence it rests on. Read it before designing anything forward-looking.
- `docs/dev/upstream-sync.md`: what has been taken from FlareSolverr and Byparr, through which commit, and every deliberate divergence with its reasoning. Read it before calling something drift. It is long: Grep for the row or heading you need, as with `CHANGELOG.md`.
- `.githooks/`: tracked `commit-msg` and `pre-commit` hooks, plus `tests/run.sh`, which proves each rule still rejects a real violation. Activate with `git config core.hooksPath .githooks`. CI runs the same checks (the Standards and Tests workflows).
- `.claude/hooks/`: the guards that screen tool calls before they run, so an unexplained `Blocked:` message comes from here. `block-dangerous-commands.sh` covers **both Bash and PowerShell** (matching only one lets a command through the other tool) and refuses a push to `main`, a bare force push (`--force-with-lease` is allowed), merging a PR (`gh pr merge` or through `gh api`), reading secret files through the shell, and the usual destructive deletes. Shell writes (`sed -i`, redirects, `cp`/`mv`, `Set-Content`) into a protected path get the same deny or ask as Edit and Write, from one table both hooks read, `protected-paths.tsv`. Merging is always the owner's call.
- `.claude/agents/`: the four review subagents to spawn with the `Agent` tool: `code-reviewer`, `doc-reviewer`, `performance-reviewer`, `security-reviewer`. `/pr-review` runs all four in parallel.

## Skills

- `/scout`: investigate one non-trivial task, then produce its plan, grounded in `file:line` citations. Use before porting from an upstream or touching the engines, sessions, or the controller. `/scout --research <question>` answers a broad question spanning many files, with no plan.
- `/deep-audit`: read-only, many-agent audit of a whole range (default the branch against `main`) before a PR or a release. Maps the range and stops for approval, runs fifteen lenses including engine parity and two-ends tracing, refutes high and medium findings before they count (`--quick` runs far fewer agents and verifies only highs), mutation-checks the range's new tests, and reports. Refuted findings go in its ledger. It never fixes anything.
- `/upstream-audit`: compare against FlareSolverr and Byparr, classify every difference as covered, missing, or deliberate, and check `/v1` compatibility and the dependency pins. Proposes the ledger update.
- `/live-check`: verify a change against live challenges through an isolated container. The unit tests cannot tell you whether a page still clears; this can.
- `/release`: cut a version end to end: decide the bump, preflight, tag, then verify the workflows and the published image digests.
- `/session-handoff`: rewrite `Handoff.md` from verified state, then bring the CHANGELOG, dependent docs, and memory store in line with it.
- `/pr-review`: review changes via the four specialist agents in parallel.
- `/debug-fix`: fix a bug: reproduce it, prove the hypothesis, fix it at the origin, pin it with a test seen failing, sweep the other engine for siblings. `--fast` ships a hotfix pull request.
- `/ship`: commit, push the feature branch, and open the pull request, confirming each step. Never pushes `main` or merges.
- `/tighten`: trim verbose docs and WHAT comments without losing vital info. Always plans first.
- `/context-budget`: what this `.claude/` config costs per turn.

## Don'ts

- Don't change the `"FlareSolverr is ready!"` banner (`flaresolverr_service.py`): clients detect session support by that string.
- Don't add `linux/386` / `linux/arm/v7` to the Docker build: Camoufox has no build for them.
