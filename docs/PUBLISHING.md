# Publishing and recovery

[GitHub Pages dashboard](https://pnelsonftp.github.io/illinois-property-scanner/dashboard/distressed-property-dashboard.html)

| Remote | Destination | Role |
|---|---|---|
| origin | [distressed-property-scanner](https://github.com/PNelsonFTP/distressed-property-scanner) | Private mirror |
| public | [illinois-property-scanner](https://github.com/PNelsonFTP/illinois-property-scanner) | Public Pages source |

Use `.venv/bin/python scripts/morning.py --catch-up` for scheduled publication. Use `--publish` for an immediate supervised release. Both remotes must be configured with the repository HTTPS URLs ending in `.git`. The job checks for a clean, synchronized main branch, runs tests and a full scan, validates, then commits only the eight datasets, latest change digest, scan metadata, generated Markdown and dashboard HTML. It pushes the mirror first, then Pages, checks both branch tips and verifies the served HTML against the SHA-256 of the committed blob.

Private data stays in ignored paths. Do not stage raw snapshots, audit logs, sheriff watch files, CSV imports, previews, local history or credentials. The mirror receives the same Git commits as the public site. The release workflow verifies [encrypted evidence backups](EVIDENCE.md) before committing output.

## Partial push or stale site

If `data/audit/publication-pending.json` exists, the next eligible check resumes that release before starting another. The publisher revalidates the files against the recorded hashes and the independent list of public paths. It verifies the backup and accepts only the recorded base or its single matching release commit on main. Only a missing fast-forward is pushed. If both repositories already match, it proceeds to live verification. A stale page or HTTP 304 cannot mark the release complete. To start recovery immediately use `.venv/bin/python scripts/morning.py --publish`. Do not delete the pending file to clear an error.

If manual inspection is needed, follow these checks.

1. Inspect `git status --short --branch`, `git log -3 --oneline` and `git ls-remote REMOTE refs/heads/main` for each remote. Review differences before proceeding. Git cannot update two hosted repositories as one transaction.
2. If a validated release commit is already present locally and just one remote is behind, verify the commit contents and that it is a fast-forward. Retry only that remote with `git push REMOTE HEAD:main`. Never force-push a scheduled update. If histories diverge, stop and reconcile before releasing.
3. For a stale site, run `.venv/bin/python scripts/morning.py --verify-pages`. Check GitHub Pages deployment status if the HTML comparison still fails. A successful push alone does not verify deployment.

For code changes, review the source and tests separately. The scheduled job never commits code changes.
