package com.raddstream.app.player.recipe

import com.raddstream.app.network.models.WireRecipe

/**
 * Hybrid recipe engine — domain types (spec `hybrid-recipe-wire-spec-20261210.md`).
 *
 * The engine is generic: it executes steps, binds `${var}` outputs, and
 * mints a file URL. It knows no host names, no per-site logic, no secrets.
 * A recipe is data the server sends; the engine never branches on `host`.
 */

/** The error classes a failure report may carry (spec §3). */
enum class RecipeErrorClass(val wire: String) {
    NETWORK("network"),
    TIMEOUT("timeout"),
    HTTP_STATUS("http_status"),
    EXTRACT_FAILED("extract_failed"),
    INVALID_RECIPE("invalid_recipe"),
    EXPIRED("expired"),
    PLAYBACK_ERROR("playback_error"),
}

/** Where a recipe attempt failed, for the report and the log. */
data class RecipeFailure(
    val errorClass: RecipeErrorClass,
    /** 1-based step index, or 0 when the failure is not tied to a step. */
    val failedStep: Int = 0,
    /** HTTP status seen at the failed step, or 0 when no response arrived. */
    val httpStatus: Int = 0,
    /** True when a file_url was minted before the failure (bridge broke vs file broke). */
    val mintedOk: Boolean = false,
    /** Human detail for the local log only — never sent in a report. */
    val detail: String? = null,
)

/** The result of running one recipe. */
sealed class RecipeOutcome {
    /** A file URL was minted; playback/download may start with it. */
    data class Minted(val minted: MintedRecipe) : RecipeOutcome()

    /** The recipe failed; see [failure] for the class and step. */
    data class Failed(val failure: RecipeFailure) : RecipeOutcome()
}

/**
 * A minted file URL and everything the player needs to use it. The URL
 * itself is never stored anywhere — it lives in memory for this play
 * only, and dies with the session.
 */
data class MintedRecipe(
    val recipe: WireRecipe,
    /** The fresh file URL. Never logged, never persisted, never reported. */
    val fileUrl: String,
    /** Per-URL headers for the final play/download request (sanitised). */
    val headers: Map<String, String>,
    /** Epoch millis when the mint happened — the re-mint clock reads it. */
    val mintedAtMs: Long,
) {
    /** True when the minted URL is older than the recipe's mint TTL. */
    fun isExpired(nowMs: Long): Boolean {
        val ttlSeconds = recipe.mintTtlSeconds ?: return true
        return nowMs - mintedAtMs > ttlSeconds * 1000L
    }
}

/** The ranked recipe set for one play, as the runner sees it. */
data class RecipePlan(
    val recipes: List<WireRecipe>,
    val releaseId: Long? = null,
    val band: String? = null,
    /** Server unix seconds from /play — the staleness clock. */
    val serverTimeSeconds: Long? = null,
    /** Report endpoint from /play, or the default when absent. */
    val reportEndpoint: String? = null,
    val recommendedRecipeId: String? = null,
    /**
     * Which recipe minted the URL now playing, once a mint has happened.
     * Set by the play launcher (the staged copy), never by the server —
     * the mid-play re-mint re-runs THIS recipe, not the recommended one,
     * because the recommended one may have changed since.
     */
    val mintedRecipeId: String? = null,
) {
    /** Recipes in try order: recommended first, then by rank. */
    fun ordered(): List<WireRecipe> {
        val ranked = recipes.sortedBy { it.rank ?: Int.MAX_VALUE }
            .take(WireRecipe.MAX_RECIPES_PER_RESPONSE)
        val recommended = recommendedRecipeId?.takeIf { it.isNotBlank() }
            ?.let { id -> ranked.firstOrNull { it.recipeId == id } }
            ?: return ranked
        return listOf(recommended) + ranked.filter { it !== recommended }
    }

    /** The recipe the server ranks first, or the first usable one. */
    fun recommendedRecipe(): WireRecipe? =
        recommendedRecipeId?.let { id -> recipes.firstOrNull { it.recipeId == id } }
            ?: recipes.firstOrNull()

    fun recipeById(id: String?): WireRecipe? =
        id?.takeIf { it.isNotBlank() }?.let { wanted -> recipes.firstOrNull { it.recipeId == wanted } }

    /** The recipe a mid-play expiry re-runs: the one that minted, else the recommended. */
    fun remintRecipe(): WireRecipe? = recipeById(mintedRecipeId) ?: recommendedRecipe()

    companion object {
        /** Default report endpoint (spec §2) when /play names none. */
        const val DEFAULT_REPORT_ENDPOINT: String = "/api/v2/recipe/report"
    }
}
