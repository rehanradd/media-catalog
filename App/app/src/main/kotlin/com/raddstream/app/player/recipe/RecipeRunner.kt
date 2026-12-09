package com.raddstream.app.player.recipe

import com.raddstream.app.network.models.WireRecipe

/**
 * Hybrid recipe engine — the runner (spec `hybrid-recipe-wire-spec-20261210.md` §2–§4).
 *
 * Tries the ranked recipes in order with NO server round-trip between
 * attempts: stale recipes are skipped (and reported as `stale`), each
 * recipe gets up to `max_attempts` (max 2), and the first mint wins.
 * Every failure is reported fire-and-forget; the runner never blocks
 * playback on a report call.
 *
 * The runner mints; it does not play. The caller sends the `played`
 * report when playback actually starts, and the `expired` report when
 * a minted URL dies mid-play — the runner only exposes those calls.
 */
class RecipeRunner(
    private val engine: RecipeEngine = RecipeEngine(),
    private val transport: RecipeTransport = OkHttpRecipeTransport(),
    private val reporter: RecipeReporter? = null,
    private val clockMs: () -> Long = System::currentTimeMillis,
) {

    /** What a full rank walk produced. */
    sealed class MintAttempt {
        /** A recipe minted; the caller may start playback with it. */
        data class Minted(val minted: MintedRecipe) : MintAttempt()

        /** Every recipe failed (or was stale); the failures are the detail. */
        data class AllFailed(val failures: List<AttemptFailure>) : MintAttempt()
    }

    /** One recipe's outcome inside a rank walk, for the UI/log. */
    data class AttemptFailure(
        val recipeId: String?,
        val failure: RecipeFailure,
    )

    /**
     * Walk [plan] in order and mint the first working file URL.
     * Returns [MintAttempt.Minted] on the first success, or
     * [MintAttempt.AllFailed] when no recipe minted.
     */
    suspend fun mintForPlay(plan: RecipePlan): MintAttempt {
        val failures = ArrayList<AttemptFailure>()
        val serverTime = plan.serverTimeSeconds ?: (clockMs() / 1000L)
        for (recipe in plan.ordered()) {
            val recipeId = recipe.recipeId
            if (recipe.isStale(serverTime)) {
                val failure = RecipeFailure(
                    errorClass = RecipeErrorClass.INVALID_RECIPE,
                    failedStep = 0,
                    detail = "stale recipe",
                )
                failures += AttemptFailure(recipeId, failure)
                reporter?.reportStale(plan, recipe)
                continue
            }
            val attempts = (recipe.maxAttempts ?: 1).coerceIn(1, WireRecipe.MAX_RECIPE_ATTEMPTS)
            var lastFailure: RecipeFailure? = null
            for (attempt in 1..attempts) {
                val startedAt = clockMs()
                when (val outcome = engine.mint(recipe, transport)) {
                    is RecipeOutcome.Minted -> return MintAttempt.Minted(outcome.minted)
                    is RecipeOutcome.Failed -> {
                        lastFailure = outcome.failure
                        reporter?.reportFailed(
                            plan = plan,
                            recipe = recipe,
                            failure = outcome.failure,
                            elapsedMs = clockMs() - startedAt,
                        )
                    }
                }
            }
            lastFailure?.let { failures += AttemptFailure(recipeId, it) }
        }
        return MintAttempt.AllFailed(failures)
    }

    /**
     * Report a play that started on a minted recipe (spec §3 `played`).
     * Called by the play launcher, not by the mint walk — a mint that
     * never reaches the player is not a play. Fire-and-forget.
     */
    fun reportPlayed(plan: RecipePlan, recipe: WireRecipe) {
        reporter?.reportPlayed(plan, recipe)
    }

    /**
     * Re-run the recipe that minted the URL now playing (spec §4 step 4).
     * The plan remembers which recipe minted ([RecipePlan.mintedRecipeId]);
     * when it does not, the recommended recipe is re-run. One recipe only —
     * the mid-play re-mint must not silently change the source mid-title.
     * Null when the re-mint fails; the caller then hands off honestly.
     */
    suspend fun remintPlan(plan: RecipePlan): MintedRecipe? {
        val recipe = plan.remintRecipe() ?: return null
        return reMint(plan, recipe)
    }

    /**
     * Report a minted URL that died mid-play (spec §3 `expired`, sent as
     * `failed` + `error_class=expired` with `minted_ok=true`). Called by
     * the caller that owns the re-mint outcome — when the re-mint fails,
     * so the server learns the recipe's mint went stale, not just that
     * the first mint failed. Fire-and-forget.
     */
    fun reportExpired(plan: RecipePlan, recipe: WireRecipe) {
        reporter?.reportExpired(plan, recipe)
    }

    /**
     * Re-run ONE recipe — the mid-play expiry path (spec §4 step 4). The
     * caller pairs this with the `expired` report it already sent when
     * the old URL died, and resumes from the saved byte offset when a
     * fresh URL comes back. Null when the re-mint fails; the caller then
     * falls to the next recipe in the plan (or hands off).
     */
    suspend fun reMint(plan: RecipePlan, recipe: WireRecipe): MintedRecipe? {
        val startedAt = clockMs()
        return when (val outcome = engine.mint(recipe, transport)) {
            is RecipeOutcome.Minted -> outcome.minted
            is RecipeOutcome.Failed -> {
                reporter?.reportFailed(
                    plan = plan,
                    recipe = recipe,
                    failure = outcome.failure,
                    elapsedMs = clockMs() - startedAt,
                )
                null
            }
        }
    }
}
