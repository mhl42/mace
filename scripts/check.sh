#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
.venv/bin/ruff check src tests scripts
.venv/bin/ruff format --check src tests scripts
.venv/bin/pytest -q
(cd frontend && npm ci --no-audit --no-fund && npm run format:check && npm run build && npm run test:e2e)
.venv/bin/python -m build --no-isolation
