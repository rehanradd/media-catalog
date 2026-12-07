package com.raddstream.app.repository

import android.content.Context
import dagger.hilt.android.qualifiers.ApplicationContext
import javax.inject.Inject
import javax.inject.Singleton
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * NV-3 (Dec 2026): the Live TV channels this device has learned are dead.
 *
 * RE-PLAN — the sweep's premise was wrong, and the code proves it: there
 * is no per-channel dead state anywhere to mark *from*. The server's
 * `GET /api/v1/live-tv/channels` serves only enabled channels
 * (`live_tv.list_channels` skips disabled ones) with no liveness field,
 * and [LiveTvChannel] carries no status — a dead channel is only
 * discoverable by pressing its handle and watching the player fail.
 * Inventing a server field is a backend change, not this lane's; probing
 * all 759 channels from the grid would be 759 network calls for a list
 * that is only ever read.
 *
 * So the marking is *learned, on this device, from the app's own failed
 * resolves*: [LiveTvViewModel.warmChannel] presses the handle with the
 * metadata-only `GET /api/v1/stream?redirect=0`. A server refusal
 * ([retrofit2.HttpException] — the server saying the handle is dead, not
 * a transport failure, which never marks) records the channel id here.
 * A later success clears it, so a recovered channel un-marks itself.
 * The grid then shows the mark and a tap on a marked channel re-checks
 * with the same cheap metadata call instead of paying a full player
 * round-trip ([LiveTvViewModel.recheckDeadChannel]).
 *
 * Storage is SharedPreferences, like the Live TV list cache in
 * [com.raddstream.app.viewmodel.LiveTvViewModel] — a set of registry ids,
 * not Room: no migration, and the ids survive a process death, a tab
 * change and a fresh channel fetch, because the row is keyed by the
 * registry id, not by the list that happened to be on screen (the same
 * reasoning as [LiveTvFavouritesRepository]).
 */
@Singleton
class LiveTvDeadChannelsRepository @Inject constructor(
    @ApplicationContext context: Context,
) {

    private val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    private val _deadIds = MutableStateFlow(readStoredIds())
    fun observeDeadIds(): Flow<Set<Int>> = _deadIds.asStateFlow()

    /** The ids currently marked dead, for callers that cannot collect a flow. */
    fun deadIds(): Set<Int> = _deadIds.value

    fun markDead(channelId: Int) {
        if (channelId == 0) return
        val updated = _deadIds.value + channelId
        if (updated != _deadIds.value) {
            _deadIds.value = updated
            storeIds(updated)
        }
    }

    fun clearDead(channelId: Int) {
        val updated = _deadIds.value - channelId
        if (updated != _deadIds.value) {
            _deadIds.value = updated
            storeIds(updated)
        }
    }

    private fun readStoredIds(): Set<Int> = runCatching {
        prefs.getString(KEY_DEAD_IDS, null)
            ?.split(",")
            ?.mapNotNull { it.trim().toIntOrNull()?.takeIf { id -> id > 0 } }
            ?.toSet()
            .orEmpty()
    }.getOrElse { emptySet() }

    private fun storeIds(ids: Set<Int>) {
        runCatching {
            prefs.edit().putString(KEY_DEAD_IDS, ids.sorted().joinToString(",")).apply()
        }
    }

    companion object {
        private const val PREFS_NAME = "live_tv_dead_channels"
        private const val KEY_DEAD_IDS = "dead_channel_ids"
    }
}
