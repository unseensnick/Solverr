# Solverr: instructions for Codex and other agents

Claude Code and Codex both work in this repository. The project's rules are written once, for both:

- **[CLAUDE.md](CLAUDE.md)** is the entry point. Read it first and follow it as if it were this file.
- **[.claude/rules/](.claude/rules/)** holds the binding rules. Read the ones marked `alwaysApply` at the
  start of the session. For the others, use the `paths` in the front matter and read each rule when
  investigating, planning or changing matching files. Read
  [engine-layer.md](.claude/rules/engine-layer.md) before planning anything that touches an engine.
- **`~/.claude/CLAUDE.md`**, when present, holds the owner's general working rules (cite before you claim,
  define done, stop and replan, plain English, say less).
- Occasional procedures live in `docs/dev/`: [release.md](docs/dev/release.md) for a release cut and
  [commit-checks.md](docs/dev/commit-checks.md) for what the git hooks check. Long records
  (`CHANGELOG.md`, `docs/dev/upstream-sync.md`) are read by section, never whole.

Where this file and those disagree, those win. This file only adds what Claude gets from its own tooling
and Codex does not.

Use Codex's planning and user-input tools for Claude's plan mode and questions. When the shared
instructions call for Sonnet lookups, use a fast available model. For Opus skeptics and deep-audit
finders, use the strongest available model. Keep the shared approval and independent-review steps.
`../FlareSolverr`, `../Byparr` and `../byparr-proxy` are read-only reference clones.

## What Claude's hooks enforce, which you follow by hand

Claude Code runs guard hooks (`.claude/hooks/`) before each command. Codex runs the same scripts through
`.codex/hooks.json` once you have trusted them in `/hooks` (re-trust after any edit to that file). Codex
does not support a hook's "ask" decision, so what Claude Code asks about runs unprompted here: a write to
`.claude/settings.json` or `.githooks/`, and content that looks like a secret. Those, and everything
below, are on you whether or not a hook fires. The git hooks in `.githooks/` run for every agent once
`git config core.hooksPath .githooks` is set; never bypass them with `--no-verify`.

- **Never push to `main`.** Work lands on a feature branch.
- **Never force-push.** `--force-with-lease` only, and only when the owner asks.
- **Never merge a pull request**, by `gh pr merge` or the API. Merging is the owner's call.
- **Push, publish, tag, or post on GitHub only on the owner's explicit OK for that action.** An OK for one
  push does not cover the next. A tag push publishes the image and the GitHub Release.
- **No recursive delete** of a drive root, the home folder, a system folder or an unresolved variable.
- **Never read secret files through the shell**: `.env*`, keys and certificates, anything under
  `secrets/`, and `deny-names.local`.
- **Never edit `.claude/hooks/`.** Build the change on a scratch copy and hand the owner a patch. Ask
  before editing `.githooks/` or `.claude/settings.json`.
- **`/live-check` and `/release` are the owner's to invoke.** Hand over a paste-ready line instead.
- **Never touch the owner's own `solverr` container.** Test containers carry a `-livetest` suffix.
- **No AI attribution** in commits, pull requests, code or docs. No em dashes anywhere.

`.codex/config.toml` is per machine and stays untracked.

## Working alongside Claude

- `Handoff.md` (gitignored) carries the current state between sessions and between agents. Read it at the
  start, and update it when you stop partway through something.
- One agent edits the tree at a time. If `git status` shows changes you did not make, stop and ask rather
  than building on them or reverting them.
- `.agents/skills/` and `.codex/agents/` are adapted copies of `.claude/skills/` and `.claude/agents/`.
  Change both in the same commit.
- Start every reply with `unseensnick,` on its own line, as CLAUDE.md asks.
