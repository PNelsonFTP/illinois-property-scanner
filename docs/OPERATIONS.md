# Operator runbook

## Daily collection

Use the project root and `.venv/bin/python`. A full run with publication is one command.

```bash
.venv/bin/python scripts/morning.py --publish
```

1. The publisher requires a clean `main` matching both configured remote branches. It checks the remote URLs and runs the offline tests first.
2. The separate [Kendall sheriff-sale index](https://kendallcountysheriff-il.roup.com/Auctions?page=1) is checked for future sales. It reconciles the advertised total against distinct auction IDs across numbered pages. The local report records errors, skipped sources and coverage. A sheriff-watch failure is reported separately after the MLS process.
3. The full profile collects all eight modes, all enabled targets, city and ZIP searches, five residential county sweeps, dedicated land and regional searches, sold and pending checks, and manual CSV matches. Review [verification](VERIFICATION.md).
4. A temporary directory on the same volume holds all writes until validation passes. A worker has 45 minutes. A failure leaves previously published files in place. Logs and fetch reports are local under `data/audit/`.
5. Both Git remotes and the actual HTML served by Pages are verified. See [Publishing](PUBLISHING.md).

The 6 AM America/Chicago schedule runs through Codex on the configured Mac. Keep the device available with Codex running, working Git credentials, network access and the checkout intact. A fresh clone needs its own schedule if it replaces that device. Avoid overlapping schedules.

## Commands

| Operation | Command after `.venv/bin/python` |
|---|---|
| Tests, watch and full refresh without publication | `scripts/morning.py` |
| Check a completed full release without a new fetch | `scripts/morning.py --validate` |
| Compare deployed HTML with current Git commit | `scripts/morning.py --verify-pages` |
| Check local history against Git | `scripts/reconcile_history.py` |
| Recover initial Git baseline and private historical replays | `scripts/reconcile_history.py --restore-baseline` |
| Refresh local sheriff leads only | `scripts/sheriff_watch.py` |
| Staged full MLS run without Git or sheriff checks | `scan.py refresh full` |
| Staged scan without residential county sweeps | `scan.py refresh daily` |
| Status recheck plus new listings only | `scan.py refresh quick` |
| Replay latest residential raw file into local preview | `scan.py --verify-only` |
| Replay a specific .json or .json.gz snapshot | `scan.py --raw-file PATH` |
| Analyze legacy data separately | `v2_compile.py` |

The recovery command expects the original full Git history. Replays are private historical candidates. They do not claim current availability, update the dashboard or change the pricing timeline.

## Diagnostic workflows

`scan.py` also supports sequential and single-mode runs. See `scan.py --help`. Single-mode and town-filtered runs write only diagnostic subsets and can replace their corresponding files. They do not have the staged publisher's full validation. Run those in a scratch copy when retaining the production baseline matters. The normal morning command rejects uncommitted changes.

Direct parallel runs support `--workers 1` through `--workers 4`, `--new-days N`, `--enable-counties`, `--include-public-records`, `--no-markdown` and mode skip flags. The default of three workers also bounds the regional passes. A complete release requires all modes, both renderers and the configured checks.

## Handling incomplete results

- Review the newest private log and `failed-fetch-*.json`. The query, location, count, duration and any failure are recorded. Resolve source or network problems before rerunning. Check the live timestamp after any failed run.
- An HTTP 429 on a listing detail page stops probes to that host. Source verification and negative inventory checks remain necessary. A rejected query or missing verification coverage can stop publication.
- A source result cap is displayed in the dashboard and logged in `data/last_scan.json`. Treat those locations as incomplete.
- A drop of more than two-thirds from a baseline of at least 20 triggers review for persistent modes. Time-window, pre-market and cave results can legitimately change sharply. Inspect source coverage and rejection reasons.
- Check the per-mode timestamp before using a saved report. A removal can mean a status change, a filter change or a source omission.
