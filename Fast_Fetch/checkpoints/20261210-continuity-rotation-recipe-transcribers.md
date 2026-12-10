# CONTINUITY rotation — 2026-12-10 (recipe transcribers entry)

Rotated verbatim out of `Fast_Fetch/CONTINUITY.md` to stay under the 12,000-byte
budget, so the public-edge sweep recipe-entry exception session could land. Nothing was
reworded or summarized.

- **2026-12-10:** Recipe transcribers: moviesdrive + animetoonhindi — `transcribe_hubcloud_drive` (drive page → gamerxyt → first R2 button href → GET probe; R2 HEAD 403s, Range GET 206, verified live on archive 26148) and `transcribe_animetoonhindi` (episode-page meta csrf-token → switch_episode → player_sources googleusercontent URL → GET probe; HEAD 400s, Range ignored, verified live; old argon route dead). Moviesdrive post/archive URLs return None (9/7 steps > v1 limit of 6) — the importer banks the drive anchor, so /play sees the drive. 15 new engine tests (62 total). Branch `fix/recipe-moviesdrive-animetoonhindi`.
