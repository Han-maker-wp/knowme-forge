#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel)"
HOOK_PATH="${REPO_ROOT}/.git/hooks/pre-commit"

chmod +x "${REPO_ROOT}/scripts/pre-commit-privacy-guard.sh"
ln -sfn "${REPO_ROOT}/scripts/pre-commit-privacy-guard.sh" "${HOOK_PATH}"
echo "Installed pre-commit privacy guard at ${HOOK_PATH}"
