# Cutting a release

A release is cut only when the owner asks. `/release` drives these steps and adds the version decision, the preflight and the verification.

1. Rename `## [Unreleased]` to `## [<version>]`, and collapse any entries in it that state the same fact: a fix to something added in the same release folds into that addition's entry.
2. Add a fresh empty `## [Unreleased]` above it.
3. Bump `version` in `package.json` and the version in the response example in `docs/api.md` to `<version>`, and commit.
4. Get that commit onto `main` through a pull request the owner merges.
5. Tag that commit and push the tag: `git tag v<version> <commit> && git push origin v<version>`.

The tag triggers `release-docker.yml` (builds + pushes the ghcr image) and `release.yml` (creates the GitHub Release from the `[<version>]` section). `release.yml` can also be run manually from the Actions tab (workflow_dispatch) with the version and an optional note. Don't bump the version mid-cycle; only at release-cut.
