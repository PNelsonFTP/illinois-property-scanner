# Operator runbook

## Daily collection

Use the project root and `.venv/bin/python`. For a scheduled run or a missed morning, use the same command.

```bash
.venv/bin/python scripts/morning.py --catch-up
```

1. The publisher requires a clean `main` matching both configured remote branches. It checks the remote URLs and runs the offline tests first.
2. The [private county watch](COUNTY_WATCH.md) runs alongside listing discovery. It checks three sheriff schedules and three treasurer calendars. An enabled source failure is reported separately from the MLS result.
3. The full profile collects all eight modes, all enabled targets, city and ZIP searches, five residential county sweeps, dedicated land and regional searches, sold and pending checks, and manual CSV matches. Review [verification](VERIFICATION.md).
4. A temporary directory on the same volume holds all writes until validation passes. A worker has 45 minutes. A failure leaves previously published files in place. Logs and fetch reports are local under `data/audit/`.
5. The collector creates a private review at `data/audit/morning-review-latest.md` and verifies an [encrypted backup](EVIDENCE.md) before publishing.
6. Both Git remotes and the actual HTML served by Pages are verified. See [Publishing](PUBLISHING.md).

## Scheduling and catch-up

The daily target is 06:00 America/Chicago, including when the Mac changes time zones. The Codex morning task and a per-user macOS LaunchAgent share the same lock and completion record. The LaunchAgent runs independently of Codex at login and on each quarter hour. macOS coalesces missed calendar checks when the computer wakes. It requires a logged-in user, a working checkout, access to Documents and the private backup, Git credentials and network connectivity. It does not power on or wake a sleeping Mac. After multiple missed days the scanner collects current inventory once. It cannot reconstruct listings that disappeared during the gap.

The check exits before 06:00, during another run or when today's release and county watch are complete. Successful checks use local hashes without network calls. If today's files predate the completion record, the first check validates their audit, both remote heads, the backup and the deployed HTML before recording success. A failed run becomes eligible again after 15, 30, 60, 120 and then 240 minutes from failure, on the next quarter-hour check. A new Chicago day resets the delay. County-only failures retry separately. Use `--publish` for an intentional immediate fresh run or to finish a pending publication without the time gate.

A failure resolving github.com during the initial read-only branch check becomes eligible after one minute, normally at the next quarter hour. This preserves the existing failure count while DNS recovers after sleep. Both remote checks still have to pass.

### Weekly reconciliation

Run `.venv/bin/python scripts/weekly_audit.py` after the morning publication. It checks the last seven Chicago dates offline, including every same-day release. Use `--through YYYY-MM-DD` to select another end date. The private result is `data/audit/weekly-audit-YYYYMMDD.json`. Review missing dates, coverage, mode changes, unmatched historical evidence and private review availability. A missing publication is a calendar gap even when multiple releases occurred on another day.

The audit uses the current validation code on recent full releases and their immediate parents. It needs full Git history and the collecting Mac's saved inputs. It stops on inconsistent counts, search plans, prices, statuses, generated views or change reports. Older regional releases have only coverage summaries. Review sheriff events and tax dates separately from listing inventory.

### On a replacement Mac

Run these as the logged-in user with a clean, synchronized main checkout. The probe tests the actual background launch context without publishing. The install command starts the first check immediately.

```bash
.venv/bin/python scripts/install_catchup.py --probe
.venv/bin/python scripts/install_catchup.py --install
```

The agent is `com.pnelson.illinois-property-scanner.catchup`. Install on one collecting Mac only. After moving a checkout, use `scripts/install_catchup.py --remove` from the original directory before installing at its new location. To suspend all scans, remove the agent and pause the Codex schedule. Background output and errors stay in the owner's `~/Library/Logs/IllinoisPropertyScanner/` directory.

### Private records

- `data/audit/morning-attempt.json` records the most recent scheduled attempt, including failures before the scan log opens. A scheduler wake alone cannot mark a scan complete.
- `data/audit/publication-pending.json` records the base commit and verified output hashes for interrupted publication. Preserve it during [recovery](PUBLISHING.md).
- `data/audit/publication-verified.json` records the Chicago date, commit, evidence backup, verification time, file hashes and private county status. A code-only commit leaves the completed day's listing hashes intact.

## Commands

| Operation | Command after `.venv/bin/python` |
|---|---|
| Run only if due, resume pending work, or retry a failed county watch | `scripts/morning.py --catch-up` |
| Immediate supervised publication or resume | `scripts/morning.py --publish` |
| Tests, watch and full refresh without publication | `scripts/morning.py` |
| Check a completed full release without a new fetch | `scripts/morning.py --validate` |
| Compare deployed HTML with current Git commit | `scripts/morning.py --verify-pages` |
| Check local history against Git | `scripts/reconcile_history.py` |
| Recover initial Git baseline and private historical replays | `scripts/reconcile_history.py --restore-baseline` |
| Refresh private county leads and tax calendars | `scripts/sheriff_watch.py` |
| Staged full MLS run without Git or sheriff checks | `scan.py refresh full` |
| Staged scan without residential county sweeps | `scan.py refresh daily` |
| Status recheck plus new listings only | `scan.py refresh quick` |
| Replay latest residential raw file into local preview | `scan.py --verify-only` |
| Replay a specific .json or .json.gz snapshot | `scan.py --raw-file PATH` |
| Analyze legacy data separately | `v2_compile.py` |

The recovery command expects the original full Git history. Replays are private historical candidates. They do not claim current availability, update the dashboard or change the pricing timeline.

## Regional recovery

Retry the normal command after an interrupted discovery. A failed regional sweep retains only filtered candidates and overlap IDs for successful, nonempty, uncapped positive calls. The cache is tied to the previous release, source code, configuration and Chicago date. Entries expire after 15 minutes, including time spent on the retry. Checkpoints cannot replace sold, pending or active rechecks. A successful promotion clears them. A separate process lock covers the complete morning command through publication.

The audit records discovery latency, response codes, retries, resumed requests and regional coverage. A read-only Realtor search gets an eight-second connection window and a 30-second read window. After a timeout, dropped connection or interrupted transfer, the scanner retries the affected request up to three times after 2, 4 and 8 seconds, with a 45-second read window. It releases the HTTP slot while waiting. Access denials, proxy errors and certificate failures stop that request. A timed-out county parcel batch gets one more try with a 15-second read window. Full-run retries may happen too late to use 15-minute regional checkpoints. All status checks still require fresh evidence.

## Diagnostic workflows

`scan.py` also supports sequential and single-mode runs. See `scan.py --help`. Single-mode and town-filtered runs write only diagnostic subsets and can replace their corresponding files. They do not have the staged publisher's full validation. Run those in a scratch copy when retaining the production baseline matters. The normal morning command rejects uncommitted changes.

Direct parallel runs support `--workers 1` through `--workers 4`, `--new-days N`, `--enable-counties`, `--include-public-records`, `--no-markdown` and mode skip flags. The default of three workers also bounds the regional passes. A complete release requires all modes, both renderers and the configured checks.

## Handling incomplete results

- Review the newest private log and `failed-fetch-*.json`. The query, location, count, duration and any failure are recorded. Resolve source or network problems before rerunning. Check the live timestamp after any failed run.
- An HTTP 429 on a listing detail page stops probes to that host. Source verification and negative inventory checks remain necessary. A rejected query or missing verification coverage can stop publication.
- A source result cap is displayed in the dashboard and logged in `data/last_scan.json`. Treat those locations as incomplete.
- A drop of more than two-thirds from a baseline of at least 20 triggers review for persistent modes. Time-window, pre-market and cave results can legitimately change sharply. Inspect source coverage and rejection reasons.
- Check the per-mode timestamp before using a saved report. A removal can mean a status change, a filter change or a source omission.
