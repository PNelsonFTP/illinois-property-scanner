# Private evidence and recovery

The full morning job backs up local raw inputs, history, previews, audit files and manual CSVs. The first supervised backup also retained six early Git inputs under `archived-inputs/`. Later backups include the working evidence folders. Keep the original dated manifest to recover the early inputs.

## Storage

- Encrypted objects and timestamped manifests live in `~/Library/Application Support/IllinoisPropertyScanner/Backups/`.
- A random AES-256-GCM key lives separately at `~/.config/illinois-property-scanner/evidence.key`. The folder and files require owner-only access. Losing the key means losing the ability to restore. The program refuses to generate a replacement for a populated store.
- The scanner compresses and encrypts each new object with a fresh nonce. Objects with the same content are shared. Every backup reads and authenticates the existing objects against the files in the current snapshot. Deleting an object can affect more than one snapshot.
- The location is independent of the checkout on the same Mac. This protects against an accidental checkout deletion. Machine loss, access by the same login and loss of the key remain risks. An independently protected copy of the store and separate key escrow remain open. There is no automatic deletion or external synchronization.

## Verification and recovery

Run from the project root. Replace `latest` with the UTC timestamp from a manifest filename to select an earlier snapshot. Choose a new recovery directory. Restoration rejects an existing destination.

```bash
.venv/bin/python scripts/evidence_backup.py
.venv/bin/python scripts/evidence_backup.py --verify latest
.venv/bin/python scripts/evidence_backup.py --verify latest --restore-to "$HOME/ScannerRecovery"
```

Compare the extracted evidence with the local files before any manual replacement. Keep restored data outside public repositories and Pages. A clean clone on a new machine cannot recover private history from the public repository.

## Publication controls

The release job excludes audit files, raw data, personal notes, backup objects and keys. The scanner redacts formatted phone numbers and email addresses from listing remarks and checks generated outputs for likely contact fields before release. These checks are heuristic and cannot recognize every format or personal name. Three unused agent fields were removed from the current Somonauk legacy input after preserving the original privately. The historical Git objects remain accessible in old revisions. Replacing shared history would require coordination across both repositories, existing clones and any copies held elsewhere.
