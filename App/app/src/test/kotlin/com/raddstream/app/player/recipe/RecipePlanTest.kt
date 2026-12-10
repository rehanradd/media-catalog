package com.raddstream.app.player.recipe

import com.raddstream.app.network.models.WireRecipe
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * Hybrid recipe engine — the ranked plan (spec §2): try order is recommended first, then by
 * rank; the mid-play re-mint re-runs the recipe that minted the playing URL, not the
 * recommended one, because the recommendation may have changed since.
 */
class RecipePlanTest {

    private fun recipe(id: String, rank: Int) =
        WireRecipe(recipeId = id, recipeVersion = 1, rank = rank)

    @Test
    fun `ordered puts the recommended recipe first`() {
        val plan = RecipePlan(
            recipes = listOf(recipe("r1", 1), recipe("r2", 2), recipe("r3", 3)),
            recommendedRecipeId = "r3",
        )
        assertEquals(listOf("r3", "r1", "r2"), plan.ordered().map { it.recipeId })
    }

    @Test
    fun `ordered without a recommendation is rank order`() {
        val plan = RecipePlan(
            recipes = listOf(recipe("r2", 2), recipe("r1", 1)),
        )
        assertEquals(listOf("r1", "r2"), plan.ordered().map { it.recipeId })
    }

    @Test
    fun `ordered caps at three recipes`() {
        val plan = RecipePlan(recipes = (1..5).map { recipe("r$it", it) })
        assertEquals(3, plan.ordered().size)
    }

    @Test
    fun `remintRecipe prefers the recipe that minted`() {
        val plan = RecipePlan(
            recipes = listOf(recipe("r1", 1), recipe("r2", 2)),
            recommendedRecipeId = "r2",
            mintedRecipeId = "r1",
        )
        assertEquals("r1", plan.remintRecipe()?.recipeId)
    }

    @Test
    fun `remintRecipe falls back to the recommended recipe when nothing minted yet`() {
        val plan = RecipePlan(
            recipes = listOf(recipe("r1", 1), recipe("r2", 2)),
            recommendedRecipeId = "r2",
        )
        assertEquals("r2", plan.remintRecipe()?.recipeId)
    }

    @Test
    fun `recipeById returns null for an unknown id`() {
        val plan = RecipePlan(recipes = listOf(recipe("r1", 1)))
        assertNull(plan.recipeById("r9"))
        assertNull(plan.recipeById(null))
        assertNull(plan.recipeById("  "))
    }
}
