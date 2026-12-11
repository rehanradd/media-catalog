package com.raddstream.app.data

import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.emptyPreferences
import androidx.datastore.preferences.core.stringPreferencesKey
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.yield
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * Revyl 3413: scrolling the "Most available" grid triggered a reload
 * with a different ordering and skeleton placeholders. Cause:
 * `kidsModeActive` was a plain `map` over DataStore, which re-emits
 * the whole preferences map on EVERY edit — and RemoteConfigWatcher
 * writes flags/theme/disclaimer/cap on each 5-minute poll (and once
 * at startup). Each same-value emission rebuilt the Browse/Search
 * Pager from page 1 via flatMapLatest. The flow must emit only on a
 * real flip; unrelated edits and same-value rewrites stay silent.
 */
class KidsModeDistinctTest {

    private val kidsKey = booleanPreferencesKey("kids_mode_active")
    private val unrelatedKey = stringPreferencesKey("theme_mode")

    private fun prefs(kids: Boolean?, theme: String): Preferences =
        emptyPreferences().toMutablePreferences().apply {
            if (kids != null) this[kidsKey] = kids
            this[unrelatedKey] = theme
        }.toPreferences()

    @Test
    fun unrelatedEditsDoNotReEmitTheSameValue() = runBlocking {
        val store = MutableStateFlow(prefs(kids = null, theme = "dark"))
        val seen = mutableListOf<Boolean>()
        val job = launch {
            store.distinctBoolean(kidsKey, default = false).collect { seen += it }
        }
        yield()
        // Remote-config poll shape: unrelated keys rewritten, kids
        // value untouched, several edits in a row.
        store.value = prefs(kids = null, theme = "dark")
        yield()
        store.value = prefs(kids = false, theme = "light")
        yield()
        store.value = prefs(kids = false, theme = "dark")
        yield()
        assertEquals(listOf(false), seen)

        // A real flip still emits, exactly once.
        store.value = prefs(kids = true, theme = "dark")
        yield()
        store.value = prefs(kids = true, theme = "light")
        yield()
        assertEquals(listOf(false, true), seen)
        job.cancel()
    }
}
