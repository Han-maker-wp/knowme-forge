# Contributing to KnowMe Forge

Thank you for contributing! Because KnowMe Forge handles personal chat workflows, **privacy hygiene is mandatory for every PR**.

## Setup

```bash
pip install -e ".[dev]"
./scripts/install-git-hooks.sh
pytest -v
```

## Non-Negotiable Contribution Rules

1. **Zero Runtime Dependencies**: Keep `src/knowme/` pure Python standard library. Do not add third-party packages to `pyproject.toml` `[project].dependencies`.
2. **Zero Network Calls in Core**: `audit_zero_network_imports(Path("src/knowme"))` must pass with zero findings.
3. **Zero Real User Data in Tests or Examples**: Use strictly fictional synthetic test fixtures. Never commit real `wxid_*`, real names, real chat logs, or local `/home/<user>/` paths.
4. **Run the Privacy Audit Before Pushing**:
   ```bash
   knowme audit-repo . --json
   ```
