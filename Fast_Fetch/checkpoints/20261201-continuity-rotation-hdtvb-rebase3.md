# CONTINUITY.md rotation — 2026-12-01 (hdtvb re-rebase onto 2b7a3c9d, log commit)

The oldest session entry below was moved verbatim out of `Fast_Fetch/CONTINUITY.md` while logging the re-rebase of `loop-hdtvb-remap` onto main 2b7a3c9d (item-10 gate landed), to bring the index back under its 12,000-byte budget. Nothing was reworded or summarized.

## 2026-12-01 - Autocrawl lock hardening (sweep-autocrawl-lock-hardening)

- The 2026-11-30 14:00 + 2026-12-01 02:00 cycles both died in `init_db`'s domains_config INSERT: the sweep holds the write lock for minutes and the 3 init attempts burned out in ~91 s (3 x 30 s busy_timeout + 0.5/1.0 s sleeps). Two layers: (1) `auto_crawl_cron.sh` retries a locked step up to 3 times with backoff 180/300/600 s (was once after 180 s); (2) `_INIT_DB_RETRY_DELAYS` (0.5, 1.0) → (30.0, 60.0) so one init_db call tolerates ~2.5 min of lock. The 30 s busy_timeout stays the live value (shared with serve via get_db). Non-lock failures never retry; a 4th lock failure fails the cycle loud. Tests: 9 new/rewritten in test_auto_crawl_cron.py (25 total) + 4 new InitDbLockRetryTests in test_database.py (258 total); local cron 25 OK, database 258 OK (skipped=1), invariants OK, manifest 10 OK. No workflow files touched. CI dispatched on the new tip; gate follows separately.

