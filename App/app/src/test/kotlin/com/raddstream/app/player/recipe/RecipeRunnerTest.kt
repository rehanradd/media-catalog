package com.raddstream.app.player.recipe

import com.raddstream.app.network.models.WireRecipe
import com.raddstream.app.network.models.WireRecipeStep
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Hybrid recipe engine — the runner (spec §2–§4): rank walk with no server round-trip between
 * attempts, stale skip, max 2 attempts per recipe, and the mid-play re-mint re-running the
 * recipe that minted. No reporter here (null) — reporting is fire-and-forget and must never
 * change the walk; the reporter itself is covered by [RecipeReporterTest].
 */
class RecipeRunnerTest {

    private fun recipe(id: String, rank: Int, provenAt: Long = 1_000_000L): WireRecipe {
        // The bridge body names the file for this recipe, so the fake can tell them apart.
        val bridge = "https://example.invalid/bridge-$id"
        return WireRecipe(
            recipeId = id,
            recipeVersion = 1,
            rank = rank,
            provenAt = provenAt,
            recipeTtlSeconds = 86_400L,
            mintTtlSeconds = 300L,
            steps = listOf(
                WireRecipeStep(type = "get", url = bridge, out = "page"),
                WireRecipeStep(
                    type = "extract", from = "page.body",
                    pattern = "https://files\\.example\\.invalid/[^\"<]+", out = "file_url",
                ),
            ),
        )
    }

    private fun plan(vararg recipes: WireRecipe, recommendedId: String? = null, serverTime: Long = 1_000_100L) =
        RecipePlan(
            recipes = recipes.toList(),
            serverTimeSeconds = serverTime,
            recommendedRecipeId = recommendedId,
        )

    /** Answers per bridge URL; a missing bridge is a 403, like a dead host. */
    private class FakeTransport(private val bodies: Map<String, String>) : RecipeTransport {
        val asked = ArrayList<String>()
        override suspend fun fetch(request: RecipeHttpRequest): RecipeHttpResponse {
            asked += request.url
            val body = bodies[request.url]
                ?: return RecipeHttpResponse(403, emptyMap(), "forbidden")
            return RecipeHttpResponse(200, emptyMap(), body)
        }
    }

    @Test
    fun `the first working recipe wins and later ranks are never fetched`() = runBlocking {
        val transport = FakeTransport(
            mapOf(
                "https://example.invalid/bridge-r1" to """<a href="https://files.example.invalid/one.mp4">""",
                "https://example.invalid/bridge-r2" to """<a href="https://files.example.invalid/two.mp4">""",
            ),
        )
        val attempt = RecipeRunner(transport = transport).mintForPlay(plan(recipe("r1", 1), recipe("r2", 2)))
        val minted = (attempt as RecipeRunner.MintAttempt.Minted).minted
        assertEquals("https://files.example.invalid/one.mp4", minted.fileUrl)
        assertEquals("r1", minted.recipe.recipeId)
        assertTrue(transport.asked.none { it.contains("bridge-r2") })
    }

    @Test
    fun `a dead rank falls to the next recipe at once`() = runBlocking {
        val transport = FakeTransport(
            mapOf(
                "https://example.invalid/bridge-r2" to """<a href="https://files.example.invalid/two.mp4">""",
            ),
        )
        val attempt = RecipeRunner(transport = transport).mintForPlay(plan(recipe("r1", 1), recipe("r2", 2)))
        val minted = (attempt as RecipeRunner.MintAttempt.Minted).minted
        assertEquals("r2", minted.recipe.recipeId)
        assertEquals("https://files.example.invalid/two.mp4", minted.fileUrl)
    }

    @Test
    fun `all ranks dead reports every failure`() = runBlocking {
        val attempt = RecipeRunner(transport = FakeTransport(emptyMap()))
            .mintForPlay(plan(recipe("r1", 1), recipe("r2", 2)))
        val failed = attempt as RecipeRunner.MintAttempt.AllFailed
        assertEquals(listOf("r1", "r2"), failed.failures.map { it.recipeId })
        assertTrue(failed.failures.all { it.failure.errorClass == RecipeErrorClass.HTTP_STATUS })
    }

    @Test
    fun `a stale recipe is skipped and never fetched`() = runBlocking {
        val transport = FakeTransport(
            mapOf(
                "https://example.invalid/bridge-r2" to """<a href="https://files.example.invalid/two.mp4">""",
            ),
        )
        // r1 was proven 2 days ago with a 1-day TTL; r2 is fresh.
        val attempt = RecipeRunner(transport = transport).mintForPlay(
            plan(recipe("r1", 1, provenAt = 1_000_000L - 2 * 86_400L), recipe("r2", 2)),
        )
        val minted = (attempt as RecipeRunner.MintAttempt.Minted).minted
        assertEquals("r2", minted.recipe.recipeId)
        assertTrue(transport.asked.none { it.contains("bridge-r1") })
    }

    @Test
    fun `the recommended recipe goes first even when it is not rank 1`() = runBlocking {
        val transport = FakeTransport(
            mapOf(
                "https://example.invalid/bridge-r1" to """<a href="https://files.example.invalid/one.mp4">""",
                "https://example.invalid/bridge-r2" to """<a href="https://files.example.invalid/two.mp4">""",
            ),
        )
        val attempt = RecipeRunner(transport = transport).mintForPlay(
            plan(recipe("r1", 1), recipe("r2", 2), recommendedId = "r2"),
        )
        val minted = (attempt as RecipeRunner.MintAttempt.Minted).minted
        assertEquals("r2", minted.recipe.recipeId)
    }

    @Test
    fun `remintPlan re-runs the recipe that minted, not the recommended one`() = runBlocking {
        val transport = FakeTransport(
            mapOf(
                "https://example.invalid/bridge-r1" to """<a href="https://files.example.invalid/one.mp4">""",
                "https://example.invalid/bridge-r2" to """<a href="https://files.example.invalid/two.mp4">""",
            ),
        )
        val runner = RecipeRunner(transport = transport)
        val minted = runner.remintPlan(
            plan(recipe("r1", 1), recipe("r2", 2), recommendedId = "r2")
                .copy(mintedRecipeId = "r1"),
        )
        assertEquals("r1", minted?.recipe?.recipeId)
        assertEquals("https://files.example.invalid/one.mp4", minted?.fileUrl)
        assertTrue(transport.asked.none { it.contains("bridge-r2") })
    }

    @Test
    fun `remintPlan returns null when the recipe is gone`() = runBlocking {
        val minted = RecipeRunner(transport = FakeTransport(emptyMap()))
            .remintPlan(plan(recipe("r1", 1)).copy(mintedRecipeId = "r1"))
        assertNull(minted)
    }
}
