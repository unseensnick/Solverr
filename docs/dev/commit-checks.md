# Commit checks

What the git hooks check, so a rejection can be read without opening the scripts. The commit message standard itself is in [workflow.md](../../.claude/rules/workflow.md) "Commits & PRs".

`.githooks/` holds the tracked copies. Activate them on a clone with:

```
git config core.hooksPath .githooks
```

- `commit-msg` rejects: a subject that is not `type(scope): summary`; a subject over 72 characters; an em dash anywhere; an AI watermark (an AI `Co-authored-by` trailer, "Generated with", the robot emoji); a bare issue number; a domain-shaped site name or scraping vocabulary. Merge, revert, fixup and squash commits pass untouched.
- `pre-commit` lints the lines a commit adds to `CHANGELOG.md`, `README.md`, `CONTRIBUTING.md`, `CLAUDE.md` and the user guides (`docs/*.md`, not `docs/dev/`) for the naming rule and em dashes, and the lines added to `docs/dev/*.md` for em dashes and a bare issue number (site names are allowed there). It checks the staged `CHANGELOG.md` (CI: the checked-out one): every `[Unreleased]` entry outside `Other` needs a bold headline whose last character is `.`, `!` or `?` (a closing quote, paren or backtick may follow), and every `[Unreleased]` entry, `Other` included, is capped at 400 characters, room for the headline and one short sentence.
- `.githooks/tests/run.sh` proves each rule above still rejects a real violation and passes a clean case. Run it after touching either hook.

CI runs all of it: the Standards workflow runs the hook self-test, then `commit-msg` on every non-merge commit and `pre-commit` over the pushed range, and the Tests workflow runs the browser-free suite on every pull request. Never bypass with `--no-verify`. If a hook fires on something legitimate, fix the hook and its self-test in the same change.
