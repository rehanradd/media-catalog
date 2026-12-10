# CONTINUITY rotation — 2026-12-10 (hybrid recipe engine, server half)

Rotated verbatim out of `Fast_Fetch/CONTINUITY.md` to stay under the 12,000-byte
budget, so the vidmoly service-label session entry could land. Nothing was
reworded or summarized.

- **2026-12-10:** Hybrid recipe engine, server half (wire spec v1) — new `Fast_Fetch/recipe_engine.py` (validate / transcribe / verify / select / report / demote), `POST /api/v2/recipe/report` answering `{"ok": true}` into ops-journal `client_recipe_reports` (demote 3 / retire 5 distinct devices), and the /play attach (`recipes` max 3, `server_time`, `recommended_recipe_id`, `report_endpoint`, no file URLs). v1 transcribers: pixeldrain + vidmoly only; hubcloud/streamtape/xCloud untranscribable (spec gaps, need extensions). 47 engine tests + 6 API tests, `test_api_v2.py` 202 OK, CI step added (274→275 suites). Branch `fix/hybrid-recipe-server`. Owed: public-edge sweep exception for recipe entry URLs (parent decision); app half is a separate build.
