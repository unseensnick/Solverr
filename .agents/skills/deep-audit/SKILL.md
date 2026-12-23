---
name: deep-audit
description: Read-only, many-agent audit of a whole range of work (default the current branch against main) for bugs, misconfiguration, missing wiring, dead code, duplicated code, rule violations, and drift between the Chrome and stealth engines. Maps a range or the current tree, points fifteen lenses at it (including two-ends tracing, where independent agents start at the write side and the read side of one value and a third compares them), refutes high and medium findings before they count, mutation-checks the range's new tests, and reports. A --quick mode reads the same range with far fewer agents and verifies only high findings. Never edits code; the owner decides what gets fixed. Use when the user asks for a broad audit, a pre-release or pre-PR audit, or "check that all the changes work together". NOT for one diff (/pr-review), drift against FlareSolverr or Byparr (/upstream-audit), or one concrete task (/scout).
argument-hint: "[<rev>..<rev> | <path> | <surface>] [--whole-tree] [--quick] [--lenses a,b] [--no-mutate] [--yes]"
disable-model-invocation: false
allowed-tools:
  - Bash(git status*)
  - Bash(git log *)
  - Bash(git diff *)
  - Bash(git merge-base *)
  - Bash(git rev-parse *)
---

Audit a whole range of Solverr work with many agents, verify high and medium findings adversarially,
and report.
**This skill writes one file, the ledger, and nothing else.** It never edits code, never fixes, never
commits. What gets fixed, and how, is the owner's call once the report is in.

How it differs from its siblings: `/pr-review` is a fast diff check with no verification,
`/upstream-audit` compares Solverr against its two upstreams, `/scout` plans one task. This one is
broad on purpose, and the map step shows what it will cost before anything expensive runs. A full run
on a large range is expensive (the same design used more than 80M tokens on a 674-file range in
another repo before these cost cuts), so reach for `--quick` unless the owner asks for full depth.

Invoking this skill opts into multi-agent review.

## Running this as Codex

Read [the shared workflow](../../../.claude/skills/deep-audit/deep-audit.workflow.js) as instructions.
The Workflow calls below describe inputs. Use bounded `spawn_agent` batches or separate passes
when working alone. Give each skeptic only its assigned findings with fresh context.
Use the actual available slots. Track completed targets in conversation and resume missing ones
manually. Workflow caching, budget enforcement and automatic worktree isolation are unavailable.
Only mutate in a verified disposable worktree when permitted. Otherwise report the skipped stage.

## Arguments

- **`--whole-tree`** or an explicit request for the entire current codebase sets `wholeTree=true`.
  Use HEAD for the inventory and the supplied range for history (default root to HEAD).
  Include unchanged and inherited lines. Respect explicit exclusions. Pass the owner's scope,
  numbered questions and known examples as `instructions` to both stages. Keep known examples
  out of new findings. Check recorded decisions for concrete present harm and cite the decision
  under root causes. In full mode every code slice gets security and performance checks.
  Report all highs and mediums. Split unfinished work into smaller passes or mark it partial.
- **No scope**: the current branch against `main` (`git merge-base main HEAD` to `HEAD`).
- **`<rev>..<rev>`**: that commit range.
- **A path**: the default range, limited to files under that path.
- **A surface name** (`sessions`, `result assembly`, `passthrough`): resolve it to paths through the
  seam-depth table in `.claude/rules/engine-layer.md` and "Where things live" in `CLAUDE.md`, then
  treat it as a path scope. If it resolves to nothing, ask.
- **`--quick`**: one map agent at medium effort; one sweep per code slice covering correctness,
  concurrency, security, dead code and the slice's own wiring; one agent each for wiring, duplication, all rule
  files, parity with sibling sites, tests, docs, tooling and replaced upstream behaviour; one agent per
  traced value, at most five. No `performance` lens. Only high findings are verified, by one skeptic
  each; medium findings are listed unverified. No critic round. It still reads the whole range.
- **`--lenses a,b`**: run only these lenses (names below). The critic stays inside the same set. In
  quick mode correctness, concurrency, security and dead share the sweep, which runs if any of them is
  selected, and parity and sibling share one agent.
- **`--no-mutate`**: skip the mutation step. It is on by default in both modes because the
  browser-free suite runs in seconds here, and `engine-layer.md` requires every new test to have been
  seen failing.
- **`--yes`**: skip the approval stop after the map.
- **A `+Nk` token target** is an approximate output budget. Mark unfinished tasks uncovered.

## The lenses

| Lens | Target | What it hunts |
|---|---|---|
| `correctness` | each code slice (`code-reviewer`) | Logic, `None` and empty handling, state, error handling, and whether changed functions still fit their callers |
| `security` | all code in whole-tree mode, otherwise slices tagged `untrusted` (`security-reviewer`) | Untrusted `/v1` and passthrough input reaching a browser, secrets and solved cookies in logs, credentials left on disk |
| `performance` | all code in whole-tree mode, otherwise slices tagged `hotpath` (`performance-reviewer`) | Browser launches, the `maxTimeout` budget, blocking the stealth loop, lock scope, unbounded growth |
| `concurrency` | each code slice | Waitress threads racing on shared state, the reaper against a session in use, locks held across I/O, floating tasks on the stealth loop, cleanup outside `finally` |
| `dead` | each code slice | Unused code, settings, env vars and branches, with a mandatory whole-tree re-search behind every "unused" |
| `dry` | each code slice (quick: one agent for all of it) | Duplication per `code-quality.md` "DRY, with a receipt": new declarations, or rules restated inline, that an existing symbol already covers by name stem, signature or the rule they encode, across `src/` and both upstreams, and a rule written once per engine that belongs in the spine |
| `rules` | `engine-layer`, `code-quality`, `architecture` and `error-handling` over the range; `security` only over slices tagged `untrusted`, `testing` only over tests slices | `engine-layer`, `code-quality`, `architecture`, `error-handling`, `security`, `testing`, checked line by line |
| `docs` | each docs slice (`doc-reviewer`) | Claims in the README, CHANGELOG, `CLAUDE.md`, rules, skills and `docs/dev` that current code contradicts, with counts re-derived |
| `tests` | each tests slice | Tests that cannot fail, over-claiming names, per-engine pairs that should be one conformance case, and a reasoned mutation of up to five |
| `tooling` | each tooling slice | Git and Claude Code hooks, CI workflows, settings and permissions: regexes that cannot match or match too much, Windows paths, rule precedence, CI steps that cannot fail |
| `wiring` | the range, twice | Packaging (Dockerfile, compose, `requirements.txt` against imports, the image's env); config and contract (every env var read against the `docs/configuration.md` table and its default, `/v1` fields declared against fields read) |
| `parity` | user-visible changes, batched | Write-once gaps between the Chrome and stealth engines, and capabilities that silently do nothing on one engine |
| `sibling` | fix commits, batched | The same defect still sitting at another site: the other engine, the other command, the same call shape elsewhere |
| `upstream` | each taken-over surface | Behaviour the replaced FlareSolverr or Byparr code had that the spine lost, walked from theirs |
| `twoends` | the riskiest write/read pairs, at most six | Two blind tracers (write side, read side) and a reconciler that reports every mismatch |

Range mode uses tags to select checks. The map tags each code slice `untrusted` (it touches `src/dtos.py`, `src/postform.py`,
`src/passthrough*.py`, `src/geo.py`, `src/redact.py` or the `/v1` controller) and `hotpath` (it touches
`src/engines/`, `src/sessions.py`, `src/passthrough*.py` or `src/async_runtime.py`). Quick mode folds
the lenses into fewer agents; the `--quick` argument above lists them.

In range mode, finders run at medium effort and report high and medium findings, at most eight per agent, plus three
lows (quick: highs, and at most eight mediums). Every finding carries an evidence label: **executed**
when a command's output decided it, **traced** otherwise. The report keeps the two apart.

## Step 0: A clean tree and a real range

Agents read the working tree, while the range is committed history, so uncommitted edits make
them report against code that is not in the range. **If `git status` is dirty, stop and ask** the owner
to commit or stash first.

Resolve `base` and `head` to short SHAs with `git rev-parse`, and state the range and its size
(`git rev-list --count <base>..<head>`, `git diff --shortstat <base>...<head>`) in one line.

## Step 1: Ground

Read these, and pass them to the workflow verbatim as `ground`:

- **`parked`**: the `## Parked` section of `Handoff.md` (gitignored, on disk), if it has one. Parked
  items are not findings.
- **`ledger`**: the output of `pwsh .claude/skills/deep-audit/ledger.ps1 load`, one line per row of
  [ledger.jsonl](../../../.claude/skills/deep-audit/ledger.jsonl). Each row carries its file's blob when it was refuted, so its status is
  decided by the code: `holds` while the file is unchanged, `recheck` once it has changed, and a row
  whose file is gone is left out. Only verifiers see it, filtered to the files a finding cites and each
  reason cut to its first sentence; a `recheck` row is a lead to re-verify, not a refutation to lean on.
  Finders never carry it.

Deliberate divergences live in `docs/dev/upstream-sync.md`, and the engine-layer rulings in
`docs/dev/engine-layer-architecture.md`. The agents are told to read those themselves; don't inline them.

## Step 2: Map, then stop for approval

```
Workflow({ scriptPath: "<repo root>/.claude/skills/deep-audit/deep-audit.workflow.js",
           args: { mode: "map", quick, base, head, wholeTree, instructions, pathFilter, lenses, ground } })
```

Four passes build the map (quick: one agent doing all four parts): slices (code, docs, tests, tooling)
with their tags, up to six write/read pairs ranked by risk (quick: five), the fix commits plus the
user-visible changes (the `[Unreleased]` entries the range added to `CHANGELOG.md`, plus `feat` and
`fix` commits), and the taken-over surfaces the range touches. The result includes an estimate of
finder agents per lens and how verification scales.

For whole-tree mode, compare the flattened literal slice paths and individual exclusions with
`git ls-tree -r --name-only HEAD`. Resolve duplicates, omissions and extra paths before approval.
Show tracked, assigned and excluded totals. Include packaging as a tooling slice plus wiring,
fixtures as tests, and all remaining tracked files as tooling or docs. Map every numbered
question to its slices. Use the local browser-free command in `CLAUDE.md` during verification.
Record the actual result or blocker and continue static checks if unavailable.

Show the owner: the slice list with sizes and tags, the pairs, the surfaces, what was excluded and why,
and the estimate (finders, plus the verification line the map returns). Then
**stop and wait**, unless `--yes` was passed. The owner may drop slices or pairs, add a pair, or narrow
the range; edit the map object to match. The map decides everything downstream, and this is the last
cheap point to fix it.

## Step 3: Audit

```
Workflow({ scriptPath: "<same>", args: { mode: "audit", quick, base, head, wholeTree, instructions, pathFilter, lenses, ground, mutate, map } })
```

`mutate` is `true` unless `--no-mutate` was passed. Complete the following stages in order.

1. **Find.** Run the selected lenses in bounded batches. Pairs past the cap are written into coverage as
   skipped.
2. **Verify.** Identical claims and scenarios on the same file and line merge (lenses overlap; the merged finding
   takes the higher one's title and failure scenario and keeps executed evidence), then skeptics told to
   refute them, defaulting to refuted, attack them. A high finding gets two at high effort: one re-reads
   the code and settles what it can by running something that changes no tracked file, the other checks
   the applicable scope rules, decisions, parked items, ledger and counterevidence.
   It survives only if both fail to refute it. Medium findings go in batches of up to five per surface
   to one skeptic doing both checks. Low findings are listed unverified. Quick mode: one skeptic doing
   both checks per high finding; medium and low findings are listed unverified.
3. **Critic** (full mode only). One agent reads the coverage table and names up to five gaps on
   high-risk ground. Those gaps get one round of finders and verification; there is no second round,
   and the report says so.
4. **Mutate.** One agent in a throwaway worktree deletes the production clause each of up to five new
   tests names, runs that test through the browser-free suite, and reports any that stay green.


## Step 4: Report

In the conversation, in the structure of [plan-output.md](../../../.claude/rules/plan-output.md): headline,
findings graded High / Medium / Low, stale docs, open questions. There is no plan section, since this is
an audit. The 700-word cap is waived for the findings list only, because a range audit's length scales
with its range. Everything around the list stays dense.

- **Each finding**: exact input or state and wrong result, bolded one-line claim, `file:line`, the lenses that raised it, the evidence label.
  High findings get the evidence prose; medium and low findings are one line.
- **Unverified**: the medium and low findings no skeptic checked (quick mode: all mediums), one line
  each, labelled unverified. They are leads, not results.
- **High findings that are still traced** go in their own short list, each with the probe that would
  settle it (a browser-free test, a log line, a `/live-check` run). They are not confirmed until
  someone runs that.
- **Stale docs** come from the `docs` lens and from any finding whose "defect" is really a doc that
  never caught up.
- **Coverage**: list every lens, slice, requested file and numbered question with status and gaps. Name every failed or skipped task and every
  gap the critic raised that was not re-run. Without this, "no findings" can't be told apart from
  "nobody looked".
- **Questions and root causes**: answer each numbered question with code paths or say what
  prevented an answer. For whole-tree or requested design reviews, group demonstrated failures
  by shared cause. Include the smallest fix, affected files and rough line count, removable
  special cases, regression risk, the check that catches it, and yes/later/no with a reason.
  Keep documented tradeoffs with present harm here. Disclose failed verification separately.
- **By surface**: group confirmed findings by surface. A surface with more than about five confirmed
  findings is flagged as a design problem for the owner rather than a list of fixes.
- **Refuted**: a count, plus any refutation the owner might want to overturn.

Say plainly that the run was read-only, and which findings still need a live check.

## Step 5: The ledger

Each refuted finding goes to the one place that keeps it, by why it was refuted:

- **A test already pins it**: nothing is written; the test is the record.
- **It is that way by design or by a ruling**: if `docs/dev/upstream-sync.md` or
  `docs/dev/engine-layer-architecture.md` records the decision, write a row of kind `design` naming that
  doc. If neither does, write no row and list it under Stale docs, so the owner adds the record.
- **Otherwise**: a row of kind `false-premise`, `harmless` or `upstream`.

Write rows with `pwsh .claude/skills/deep-audit/ledger.ps1 add -Path <rows.json>`, a JSON array of
`{file, symbol, line, claim, reason, kind, doc, range}` with `file` repo-relative and `symbol` the
function or class the finding is about (it survives edits a line number does not). **Leave the ledger
uncommitted**; committing it is the owner's call. `ledger.ps1 prune` drops rows whose file is gone, and
`ledger.ps1 render` prints the ledger as a table.

## Rules

- Read-only. No code edits, no fixes, no commits, no pushes. The ledger is the only write.
- Never skip the approval stop after the map unless `--yes` was passed.
- Never report a finding the verifiers refuted, and never promote a traced high finding to confirmed.
- Never let a zero stand for coverage: a lens that returned nothing is reported with what it searched.
- No em dashes, no AI watermarks, in the report or the ledger.
