# Contributing: git flow

| Branch | From | Merges into | Lives |
|---|---|---|---|
| `main` | — | — | forever; production, every commit is a release or a hotfix |
| `develop` | `main` | — | forever; integration, the next release |
| `feature/<topic>` (`feat/`, `fix/`, `chore/`, `perf/`, `docs/` too) | `develop` | `develop` (PR) | until merged |
| `release/X.Y.Z` | `develop` | `main` (PR), then back to `develop` | while stabilizing the release |
| `hotfix/X.Y.Z` | `main` | `main` (PR), then back to `develop` | until merged |

`ci.yaml` rejects pull requests that break these rules (e.g. a `feature/*` to `main`). CI runs on every branch push,
on pull requests to `develop` and `main`, and when the release workflows dispatch it. Dependabot targets `develop`.

**Branch protection** (GitHub, on `main` and `develop`, admins included): no direct push, no force push, no
deletion; a pull request with every `CI` job green (`Git flow branch rules`, `Lint and types`, `Tests`, `Workflow
lint`, `Image build and smoke test`) and resolved conversations. No approval required (solo
maintainer: GitHub does not let you approve your own PR). `main` also requires the branch to be up to date.
Only **merge commits** are allowed: a squash or rebase would rewrite the release commits, and `main` and
`develop` would stop sharing history (every back-merge would conflict). Merged branches are deleted
automatically. Tags (`vX.Y.Z`) are not protected and are pushed directly.

## Feature

```bash
git switch develop && git pull
git switch -c feature/my-topic
# ... commits ...
git push -u origin feature/my-topic
gh pr create --base develop
```

After the merge, `build.yaml` publishes `:develop` images.

## Release (automated)

1. **Actions → Release start → Run workflow** (`type: release`, `bump: minor|patch|major|beta|current`).
   It branches `release/X.Y.Z` from `develop`, sets the version everywhere (`scripts/version.py`: `backend/pyproject.toml`), runs CI on it and opens the pull request to `main`.
   Same from a terminal: `gh workflow run release-start.yaml -f type=release -f bump=minor`.
2. Last fixes only, pushed to `release/X.Y.Z`; merge the pull request (merge commit) once CI is green.
3. `release.yaml` then, by itself: checks the version, tags `vX.Y.Z` and creates the GitHub release (notes from
   the merged pull requests, by label: `.github/release.yml`), dispatches `build.yaml` on the tag
   (`:X.Y.Z`, `:X.Y`, `:latest`; a `X.Y.Z-beta.N` is a pre-release and only gets its own tag), deletes the branch
   and opens the back-merge pull request `main` → `develop` (CI dispatched on `main` for its checks): merge it.
4. Deploy (backend/DEPLOY.md): `ssh root@poney.pianoml.org 'OCR_IMAGE_TAG=X.Y.Z bash -s' < backend/deploy/install.sh`.

Versions must agree in every file: CI checks it (`scripts/version.py check`, Workflow lint job).

## Hotfix

Same workflow with `type: hotfix` (`bump: patch`): `hotfix/X.Y.Z` from `main`, pull request to `main`, then the
same automatic tag, release, images and back-merge.

Runs started by the release workflows use `GITHUB_TOKEN`, whose pushes and pull requests trigger no workflow: they
dispatch `ci.yaml` themselves, so the required checks report on the release branch and on `main`. Repository
setting needed: *Actions → General → Allow GitHub Actions to create and approve pull requests*.

## Rules of thumb

- Database migrations only move forward: a rollback across a migration needs a database backup.
- Tests: `make lint` and `make test` in `backend/` (see backend/README.md).
- With the `git-flow` CLI (`git flow init -d`), the same names apply: `feature/`, `release/`, `hotfix/`,
  version tag prefix `v`.
