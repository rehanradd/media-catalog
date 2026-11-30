# EMBEDPK soft-delete — gate-ready plan (prep only, NOT applied)

Branch: `dataflag-embedpk-softdelete` (from `origin/main` `cb0c7f8d`, 2026-11-30).
Status: PREP ONLY. Nothing in this branch touches the live DB, the live tree,
or any service. The gate that applies this is a separate, later operation.

## Evidence

- Host `embedpk.net` is NXDOMAIN from a public resolver (Google DoH status 3,
  Phase 5 census, 2026-11-29) — the domain does not exist, so it cannot answer
  from any egress. The pkembed service itself lives on (`pkembed.site`); only
  the `embedpk.net` mirror domain is dead.
- Predicate (exact, from `Fast_Fetch/soft_delete_embedpk.py`, identical on
  `origin/main`): `service = 'embedpk.net'`. No row under any other label
  points at the host (verified in the Phase 5 census).

## Live row counts (re-counted 2026-11-30, read-only, mode=ro)

Source DB: `/home/ubuntu/radd-stream-data/merged_catalog_20261025.db`
(12,390,936,576 B at 05:22 PKT 30 Nov).

| table | total rows `service='embedpk.net'` | live (not dead) | already dead |
|---|---|---|---|
| `download_sources` | 16,338 | 16,338 | 0 |
| `cat_links` | 16,329 | 16,292 | 37 |

Phase-5 prep (2026-11-29) for comparison: 16,338 `download_sources`
(all `status='active'`) + 16,329 `cat_links` — **identical: the prep is
still exact, zero drift in 24 h.**

## Rollback CSVs

- Committed in this branch (from the 29 Nov prep):
  `Fast_Fetch/checkpoints/20261129-embedpk-rollback-download_sources.csv`
  (16,339 lines = header + 16,338 rows),
  `Fast_Fetch/checkpoints/20261129-embedpk-rollback-cat_links.csv`
  (16,330 lines = header + 16,329 rows).
- Refresh (2026-11-30, read-only dry-run on the VM, job PID 1780750,
  `/tmp/embedpk-refresh-20261130/`): fresh export is **md5-identical** to
  the committed CSVs (`cat_links` 922f64de7aed8b9c5bfc02b4692fd75e,
  `download_sources` 81fdadf18c586100d4d046e7a44a2033) — the 29 Nov files
  are still exact, no refreshed copies needed. The gate still regenerates
  rollback CSVs fresh at gate time from the gate backup's DB; the committed
  files are the verified baseline, not the gate's source.

## Soft-delete statements (what the gate runs)

Run ONLY via the script, never by hand SQL, and ONLY after the gate backup
exists (the script refuses `--apply` without `--backup <existing file>`):

```bash
python3 -S Fast_Fetch/soft_delete_embedpk.py --db <catalog.db> \
    --out-dir /tmp/embedpk-rollback --backup <gate-backup.db>
python3 -S Fast_Fetch/soft_delete_embedpk.py --db <catalog.db> \
    --out-dir /tmp/embedpk-rollback --backup <gate-backup.db> --apply
```

What `--apply` does, bounded by `service = 'embedpk.net'`:

```sql
UPDATE download_sources SET status = 'dead'
 WHERE service = 'embedpk.net' AND status != 'dead';
UPDATE cat_links SET state = 'dead'
 WHERE service = 'embedpk.net' AND state != 'dead';
```

Rows already dead are untouched; no row is deleted. The script verifies
zero live rows for the host in both tables afterwards and exits non-zero
if any remain.

## Backup-first requirement (hard)

1. Full gate backup FIRST (`sqlite3 .backup` of the live catalog) + page_count
   and posts/download_sources/releases counts verified EXACT before any write.
2. The gate backup file must exist on disk before `--apply` is invoked; the
   script checks this itself.
3. Rollback CSVs are written (fresh, at gate time) BEFORE the UPDATEs.
4. No sweep, no `merge_fleet.py` merge, and no rogue `link_state_runner`
   running during the backup or the apply (checked after the sweep stop AND
   immediately before the backup, per the 29 Nov lesson).
5. Full gate rules apply: sweep stopped, counts stable x2, backup integrity
   `ok`, HEAD asserted, live tests after, sweep relaunched.

## Rollback procedure

If the apply must be reversed (or the gate aborts after a partial apply):

```bash
python3 -S Fast_Fetch/soft_delete_embedpk.py --db <catalog.db> \
    --out-dir /tmp/embedpk-rollback --restore
```

`--restore` writes the prior values back row by row from the rollback CSVs
(`download_sources.status`, `cat_links.state` + `playability`, keyed by `id`)
and prints the restored counts. Verify with the queries below afterwards.
If the gate backup is the cleaner route (DB-level corruption or doubt), restore
from the gate backup instead — the CSV restore is for a clean logical undo.

## Verification queries (gate runs before AND after)

```sql
-- before: must equal the rollback CSV row counts (and the table above)
SELECT COUNT(*) FROM download_sources WHERE service = 'embedpk.net';
SELECT COUNT(*) FROM download_sources
 WHERE service = 'embedpk.net' AND status != 'dead';
SELECT COUNT(*) FROM cat_links WHERE service = 'embedpk.net';
SELECT COUNT(*) FROM cat_links
 WHERE service = 'embedpk.net' AND state != 'dead';
-- after: both live counts must be 0; totals unchanged
SELECT COUNT(*) FROM download_sources WHERE service = 'embedpk.net';
SELECT COUNT(*) FROM cat_links WHERE service = 'embedpk.net';
-- spot check: no other service touched (totals move only by the two deltas)
SELECT COUNT(*) FROM download_sources WHERE status = 'dead';
SELECT COUNT(*) FROM cat_links WHERE state = 'dead';
```

Live smoke after the apply: `/api/v1/posts` 200, one play 200, one stream 302,
`/api/v1/related` 200 — then relaunch the sweep and confirm a wrapper + child
are running.

## What this branch does NOT do

- Does NOT apply the soft-delete. Does NOT gate, merge, or fast-forward main.
- Does NOT touch `/opt/radd-stream`, the live DB, or any service.
- The only code change on this branch is none: docs + the two committed
  29 Nov rollback CSVs (already on main) + this plan. `soft_delete_embedpk.py`
  is byte-identical to `origin/main`.
