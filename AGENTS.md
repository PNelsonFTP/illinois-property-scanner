# Illinois Property Scanner

- Work at the repository root with the existing Python 3.12 virtual environment. Run `.venv/bin/python -m pytest -q` for the offline suite. Node.js enables the dashboard interaction test.
- For the scheduled release use `.venv/bin/python scripts/morning.py --publish` once. The command tests, collects, validates, commits generated files, pushes to both existing remotes and checks the served dashboard. Use `--validate` to inspect current files offline or `--verify-pages` to check deployment without rerunning collection.
- Keep backup keys, encrypted objects, private morning reviews, raw inputs, private auction leads, local history, CSV imports, audits and credentials out of Git. Both repositories receive the same public release. Do not report publication until Pages serves the validated HTML.
- See [operations](docs/OPERATIONS.md), [publication recovery](docs/PUBLISHING.md), [verification](docs/VERIFICATION.md) and [deferred work](docs/TAKEOVER.md). Lake Holiday includes Wildwood under Sandwich. Sheridan is separate. Keep pre-market, rental and sheriff-sale records separate from active for-sale listings.
- Read the private morning review under `data/audit/` for county coverage and parcel exceptions. Protect the separate [encrypted evidence store](docs/EVIDENCE.md).
