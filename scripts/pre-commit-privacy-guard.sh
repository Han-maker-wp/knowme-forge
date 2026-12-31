#!/usr/bin/env bash
# Pre-commit privacy guard for KnowMe Forge.
# Blocks commits containing wxid_*, bank cards, payment order IDs, DB keys,
# forbidden vault files, or real local user home paths.
set -euo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel)"
PYTHONPATH="${REPO_ROOT}/src:${PYTHONPATH:-}" python3 -m knowme audit-repo "${REPO_ROOT}"
