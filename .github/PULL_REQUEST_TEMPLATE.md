## Summary

Describe what this pull request changes and why.

## Related Issue

Closes #<!-- issue number, if applicable -->

## Test Checklist

Run all local checks before requesting review:

- [ ] `pytest -q` (e.g., `.\.venv\Scripts\python.exe -m pytest -q`)
- [ ] `node --test tests/js/`
- [ ] `python scripts/tailwind.py check`
- [ ] `python scripts/check_privacy.py`

## Privacy & Asset Check

- [ ] Confirmed this PR introduces no `.env` secrets, API keys, `data/` files, personal host paths, or unapproved third-party assets.
- [ ] Confirmed all code, comments, and documentation are in English (outside intentional locale files under `web/locales/` and `app/locales/`).

## Contribution Licensing

- [ ] I confirm that my contribution is licensed under the **PolyForm Noncommercial License 1.0.0 (`PolyForm-Noncommercial-1.0.0`)** (Source-Available, Non-Commercial) as stated in [`LICENSE`](LICENSE) and [`CONTRIBUTING.md`](CONTRIBUTING.md).
