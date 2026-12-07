package com.raddstream.app.repository

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * NV-3 (Dec 2026): the learned-dead channel ids — a set of registry ids
 * in SharedPreferences, so a channel the app's own failed resolve marked
 * dead stays marked across a process death and a fresh channel fetch.
 * The "leave the tab, come back — still marked" acceptance is the
 * [aNewRepositoryOverTheSameStoreStillSeesTheMark] test: a fresh
 * repository instance over the same store is exactly what a fresh Live TV
 * visit builds.
 */
@RunWith(RobolectricTestRunner::class)
class LiveTvDeadChannelsTest {

    private lateinit var context: Context

    @Before
    fun setUp() {
        context = ApplicationProvider.getApplicationContext()
        context.getSharedPreferences("live_tv_dead_channels", Context.MODE_PRIVATE)
            .edit().clear().commit()
    }

    private fun repository() = LiveTvDeadChannelsRepository(context)

    @Test
    fun markThenClear() = runBlocking {
        val repo = repository()
        assertEquals(emptySet<Int>(), repo.observeDeadIds().first())
        repo.markDead(14)
        assertEquals(setOf(14), repo.observeDeadIds().first())
        assertEquals(setOf(14), repo.deadIds())
        repo.clearDead(14)
        assertEquals(emptySet<Int>(), repo.observeDeadIds().first())
    }

    @Test
    fun aNewRepositoryOverTheSameStoreStillSeesTheMark() = runBlocking {
        repository().markDead(7)
        assertEquals(setOf(7), repository().observeDeadIds().first())
    }

    @Test
    fun markingTwiceKeepsOneRowAndClearingAnUnknownIdIsANoOp() = runBlocking {
        val repo = repository()
        repo.markDead(7)
        repo.markDead(7)
        assertEquals(setOf(7), repo.observeDeadIds().first())
        repo.clearDead(999)
        assertEquals(setOf(7), repo.observeDeadIds().first())
    }

    @Test
    fun aGarbageStoredValueReadsAsNoMarks() = runBlocking {
        context.getSharedPreferences("live_tv_dead_channels", Context.MODE_PRIVATE)
            .edit().putString("dead_channel_ids", "abc,,0,-3, 9 ").commit()
        // Only the positive id survives: garbage, blanks, zero and
        // negatives are never a channel.
        assertEquals(setOf(9), repository().observeDeadIds().first())
    }

    @Test
    fun zeroIsNeverAMark() = runBlocking {
        val repo = repository()
        repo.markDead(0)
        assertTrue(repo.observeDeadIds().first().isEmpty())
    }
}
