## Summary

<!-- Describe what changed and why. -->

## Verification

- [ ] `python -B scripts/check_imports.py`
- [ ] `python -B scripts/run_selftests.py --plugin` (or explain what was skipped)
- [ ] `uv build --out-dir dist/check && python -B scripts/selftest_wheel.py dist/check` (when touching packaging, docs examples, or client setup)

## Checklist

- [ ] Core runtime remains pure Python 3.10+ standard library (zero mandatory deps)
- [ ] No secrets, tokens, `.db` files, or private `HANDOFF.md` content committed
- [ ] Updated `docs/` / `docs/en/` and `CHANGELOG.md` if user-facing behavior changed
