# Testing, pull requests, and releases

## The rules

1. Every change reaches `main` through a pull request and the merge queue: **CI ok** must pass on the pull request, then again in the queue on the pull request combined with `main`.
2. `main` is always releasable. A release is an annotated tag `vX.Y.Z` on a `main` commit.
3. The version lives in one place: `__version__` in `src/mace/__init__.py`. The package, `mace --version`, `/api/health`, the MCP server, and page attribution all read it.
4. A published tag is never moved or reused. A broken release is fixed by the next patch version.

## What runs where

| Trigger | Workflow | Runs |
| --- | --- | --- |
| Pull request | `ci.yml` | Linux with Python 3.14: a quick check, about 4 minutes |
| Merge queue | `ci.yml` | Linux with Python 3.11 and 3.14; Apple Silicon and Intel macOS with Python 3.14 |
| Push to `main` | `ci.yml` | The same as the merge queue |
| Tag `vX.Y.Z` | `release.yml` | Tag checks, the full `ci.yml` on the tagged commit, then the GitHub release |

Each CI job runs `scripts/check.sh`, the same script you run locally:

- Lint and formatting: ruff and Prettier.
- The Python tests and the OCR check.
- The frontend build and the Playwright browser journeys.
- The package build and `scripts/check-package.py`, which installs the wheel into a clean environment from `requirements.lock`, runs `pip check`, starts `mace serve`, and checks that it serves the browser UI and the right version.

**CI ok** is the only required check. It passes only when every job passed. Its name stays the same when jobs change, so branch protection never needs editing.

A new push to a pull request cancels that pull request's running checks. Runs on `main` and on tags always finish.

## Merging

A pull request is never updated with `main` by hand. When its quick check passes, add it to the merge queue (**Merge when ready**, or `gh pr merge <n> --merge`). The queue tests it on every machine together with `main` and the pull requests queued ahead of it, then merges it; if that fails, it leaves the queue and `main` is unchanged. Two pull requests that each pass alone but break together are caught there.

Keep pull requests small and short-lived: one change each, merged soon after it is opened, rather than branches that build on each other and wait.

Intel macOS runs everything except OCR: the OCR check and the OCR test are skipped with `MACE_SKIP_OCR=1`. Homebrew no longer publishes Intel packages, so Tesseract builds from source for longer than any CI timeout. On an Intel Mac, OCR needs a Tesseract that you install yourself. Without the flag, a missing Tesseract fails the checks, so a broken installation elsewhere cannot pass unnoticed.

## Before opening a pull request

```bash
./scripts/check.sh
```

On a machine without Tesseract, use `MACE_SKIP_OCR=1 ./scripts/check.sh`.

## Dependencies

- **Python:** a pin lives in both `pyproject.toml` (for people who install the package) and `requirements.lock` (exact versions and hashes, which CI and the installer use). Change both. Then refresh the hashes with the command in the lock's header. If the two disagree, `scripts/check-package.py` fails with both versions.
- **Frontend:** `frontend/package-lock.json`. Change it with `npm install <package>@<version>` in `frontend/`.
- **GitHub Actions:** pinned by commit. Dependabot opens one grouped pull request a week.
- **npm version updates:** Dependabot opens one grouped pull request a week for `frontend/`. It updates `package.json` and `package-lock.json` together, so it can be merged once **CI ok** passes.
- **Security updates:** Dependabot opens these for Python and npm packages.

### Dependabot pull requests for Python

Dependabot changes only `pyproject.toml`, never `requirements.lock`, so a Python pull request from Dependabot fails CI as opened. Do not close it: it reports a vulnerable dependency, and closing it leaves that dependency in place. Finish it on its own branch instead:

1. Check out the Dependabot branch.
2. Set the same version in `requirements.lock` that Dependabot set in `pyproject.toml`.
3. Regenerate the hashes with the command in the lock's header:

   ```bash
   uv pip compile requirements.lock --no-deps --generate-hashes --no-header --no-annotate -o requirements.lock
   ```

4. Commit, push to the same branch, and merge once **CI ok** passes.

## Releasing

Versions follow [Semantic Versioning](https://semver.org). Before 1.0.0, a minor version may change behavior and a patch version only fixes.

1. Open a pull request named "Release X.Y.Z" that moves the **Unreleased** entries of `CHANGELOG.md` under a new `X.Y.Z` heading with the date, and sets `__version__` in `src/mace/__init__.py`, `VERSION=` in the install instructions of `README.md` and `docs/get-started/install.md`, and `version` in the agent plugins' manifests (`.claude-plugin/marketplace.json`, and `.claude-plugin/plugin.json` and `.codex-plugin/plugin.json` in `plugins/mace` and `plugins/mace-messages`; a test checks they match). Merge it when **CI ok** passes.
2. Tag the merge commit on `main` and push the tag:

   ```bash
   git switch main && git pull --ff-only
   git tag -a vX.Y.Z -m "MACE X.Y.Z"
   git push origin vX.Y.Z
   ```

3. The **Release** workflow then:
   1. checks that the tag matches `__version__` and the `VERSION=` lines of the install instructions, and points to a commit on `main`;
   2. runs the full CI on that commit;
   3. publishes a GitHub release with the wheel, the source archive, `requirements.lock`, `SHA256SUMS`, generated release notes, and signed build provenance.

4. Anyone can verify a downloaded file:

   ```bash
   gh attestation verify mace_local-X.Y.Z-py3-none-any.whl --repo mhl42/mace
   ```

If the workflow fails before publishing, fix the cause on `main` through a pull request, then release the next patch version. Leave the failed tag in place.
