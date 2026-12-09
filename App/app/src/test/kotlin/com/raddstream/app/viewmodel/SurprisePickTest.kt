package com.raddstream.app.viewmodel

import com.raddstream.app.network.models.Post
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.random.Random

/**
 * MM UI/UX top-10 #7: Surprise me — one uniform pick from the discovery
 * pool, or null when the pool is empty.
 */
class SurprisePickTest {

    private fun post(id: Int) = Post(
        id = id,
        title = "Title $id",
        cleanTitle = "Title $id",
        year = 2026,
        contentType = "movie",
        posterUrl = null,
    )

    @Test
    fun `empty pool picks nothing`() {
        assertNull(surprisePickFrom(emptyList()))
    }

    @Test
    fun `single-item pool always picks it`() {
        val only = post(7)

        assertEquals(only, surprisePickFrom(listOf(only)))
    }

    @Test
    fun `pick always comes from the pool`() {
        val pool = (1..10).map { post(it) }
        val random = Random(42)

        repeat(50) {
            val picked = surprisePickFrom(pool, random)
            assertTrue(pool.contains(picked))
        }
    }

    @Test
    fun `seeded pick is deterministic`() {
        val pool = (1..10).map { post(it) }

        assertEquals(
            surprisePickFrom(pool, Random(123))?.id,
            surprisePickFrom(pool, Random(123))?.id,
        )
    }

    @Test
    fun `seeded pick reaches more than one title`() {
        val pool = (1..10).map { post(it) }
        val picked = (0..49).mapNotNull { surprisePickFrom(pool, Random(it))?.id }.toSet()

        assertTrue(picked.size > 1)
    }
}
