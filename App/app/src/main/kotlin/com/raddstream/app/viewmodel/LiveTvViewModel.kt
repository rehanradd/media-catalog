package com.raddstream.app.viewmodel

import android.content.Context
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import androidx.media3.common.MimeTypes
import com.raddstream.app.network.models.LiveTvChannel
import com.raddstream.app.network.models.LiveTvChannelsResponse
import com.raddstream.app.player.PlayerSessionStore
import com.raddstream.app.repository.CatalogRepository
import com.raddstream.app.repository.LiveTvDeadChannelsRepository
import com.raddstream.app.repository.LiveTvFavouritesRepository
import com.raddstream.app.ui.screens.categoryLabel
import com.raddstream.app.ui.screens.countryLabel
import com.raddstream.app.ui.screens.languageLabel
import dagger.hilt.android.lifecycle.HiltViewModel
import dagger.hilt.android.qualifiers.ApplicationContext
import java.io.IOException
import javax.inject.Inject
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout
import retrofit2.HttpException

/**
 * The Live TV tab's state: one server fetch, then client-side filtering.
 *
 * The served list is 759 channels (measured 2026-11-16 — the "17
 * channels" the old comment claimed is years stale), a 167 KB body, so
 * the category chips and the name search filter the rows already on the
 * device instead of a network round-trip per tap. The endpoint's own
 * `?category=` filter stays available for a day the list grows large
 * enough to page.
 *
 * A channel is played by its signed `stream_id` handle through the existing
 * player — this ViewModel never holds, shows or routes an upstream URL.
 *
 * App-design audit #13: the last good list is cached on this device, so a
 * down server shows yesterday's channels (labelled as cached) instead of
 * a dead tab. The tab itself is never hidden — the backend fix for the
 * 503 is a server job; the app's job is to fail gracefully.
 */
@HiltViewModel
class LiveTvViewModel @Inject constructor(
    private val repository: CatalogRepository,
    private val favouritesRepository: LiveTvFavouritesRepository,
    private val deadChannelsRepository: LiveTvDeadChannelsRepository,
    @ApplicationContext private val context: Context,
) : ViewModel() {

    data class UiState(
        val isLoading: Boolean = true,
        val channels: List<LiveTvChannel> = emptyList(),
        val categories: List<String> = emptyList(),
        val selectedCategory: String? = null,
        val query: String = "",
        val error: String? = null,
        /** True when [channels] are the saved list, not a fresh fetch. */
        val showingCached: Boolean = false,
        /** When the saved list in [channels] was stored (epoch millis), or null when fresh or unknown. */
        val cachedAtMillis: Long? = null,
        /** The starred channel ids, from Room — the star survives a tab change and a fresh fetch. */
        val favoriteChannelIds: Set<Int> = emptySet(),
        /** True while the Favourites chip owns the grid: only starred channels show. */
        val showFavoritesOnly: Boolean = false,
        /**
         * NV-3 (Dec 2026): the channel ids this device has learned are
         * dead — see [LiveTvDeadChannelsRepository]. The grid marks them
         * instead of letting the viewer pay a player round-trip to find out.
         */
        val deadChannelIds: Set<Int> = emptySet(),
        /**
         * NV-3: the one-shot notice from a dead channel's re-check — shown
         * once by the screen, then cleared. Null when there is nothing to say.
         */
        val deadNotice: String? = null,
    ) {
        /** What the grid shows: favourites first, then the chosen category, then the search across name + language + country + category. */
        val visibleChannels: List<LiveTvChannel>
            get() {
                val byFavourites = if (showFavoritesOnly) {
                    channels.filter { it.id in favoriteChannelIds }
                } else {
                    channels
                }
                val byCategory = if (selectedCategory == null) {
                    byFavourites
                } else {
                    byFavourites.filter { it.category == selectedCategory }
                }
                val needle = query.trim().lowercase()
                return if (needle.isEmpty()) {
                    byCategory
                } else {
                    byCategory.filter { liveTvChannelMatches(it, needle) }
                }
            }
    }

    private val _uiState = MutableStateFlow(UiState())
    val uiState = _uiState.asStateFlow()

    init {
        // E2 slice 1: the starred ids are a Room flow, so a star tapped on
        // the grid lands in the state on its own — the ViewModel never
        // re-reads the table, and a star survives leaving the tab because
        // the row outlives the screen that wrote it.
        viewModelScope.launch {
            favouritesRepository.observeFavoriteIds().collect { ids ->
                _uiState.update { it.copy(favoriteChannelIds = ids) }
            }
        }
        // NV-3 (Dec 2026): the learned-dead ids ride the same flow shape
        // as the stars, so the grid repaints its marks on its own.
        viewModelScope.launch {
            deadChannelsRepository.observeDeadIds().collect { ids ->
                _uiState.update { it.copy(deadChannelIds = ids) }
            }
        }
        // Live TV review D1: stale-while-revalidate — paint the saved list
        // at once, then refresh behind it. The skeleton only runs when
        // there is nothing at all to show; the 45 s budget and the one
        // silent retry stay untouched.
        // Video-audit #9 (Nov 2026): the served list is de-duplicated
        // before it is shown, so a channel the registry files twice can
        // never paint twice — the cached list is de-duplicated too, so a
        // stale cache cannot resurrect a duplicate the fresh fetch removed.
        loadCache()?.let { cached ->
            _uiState.update {
                it.copy(
                    channels = deduplicateLiveTvChannels(cached.channels),
                    categories = cached.categories,
                    showingCached = true,
                    cachedAtMillis = cached.savedAtMillis,
                )
            }
        }
        refresh()
    }

    private var refreshJob: Job? = null

    fun refresh() {
        // Live TV review D9: one fetch at a time — a double-tap Retry must
        // not spawn a second fetch whose late failure could overwrite
        // fresh channels with the cached list + error.
        if (refreshJob?.isActive == true) return
        refreshJob = viewModelScope.launch {
            _uiState.update { it.copy(isLoading = true, error = null) }
            try {
                val response = fetchChannelsWithRetry()
                saveCache(response.channels, response.categories)
                _uiState.update {
                    it.copy(
                        isLoading = false,
                        channels = deduplicateLiveTvChannels(response.channels),
                        categories = response.categories,
                        error = null,
                        showingCached = false,
                        cachedAtMillis = null,
                    )
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                // Audit #13/#14: plain words, never a raw code — and the
                // last good list stays on screen when there is one.
                val cached = loadCache()
                if (cached != null) {
                    _uiState.update {
                        it.copy(
                            isLoading = false,
                            channels = deduplicateLiveTvChannels(cached.channels),
                            categories = cached.categories,
                            error = LIVE_TV_TROUBLE,
                            showingCached = true,
                            cachedAtMillis = cached.savedAtMillis,
                        )
                    }
                } else {
                    _uiState.update {
                        it.copy(isLoading = false, error = LIVE_TV_TROUBLE)
                    }
                }
            }
        }
    }

    /**
     * Screenshot-fix (2026-11-16): the channel list is a 167 KB body and
     * the phone that photographed an empty Live TV tab was on a 2-25 KB/s
     * connection — one stalled read must not be the whole story. One
     * silent retry for a transport failure (a read timeout is an
     * [IOException]) before the error/cache path in [refresh] below; a
     * second failure is the error, not a third attempt. Cancellation
     * aborts at once, never retries.
     */
    private suspend fun fetchChannelsWithRetry(): LiveTvChannelsResponse {
        var attempt = 0
        while (true) {
            attempt++
            try {
                return repository.getLiveTvChannels()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: IOException) {
                if (attempt >= LIVE_TV_FETCH_MAX_ATTEMPTS) throw error
                delay(LIVE_TV_FETCH_RETRY_DELAY_MS)
            }
        }
    }

    private fun saveCache(channels: List<LiveTvChannel>, categories: List<String>) {
        runCatching {
            context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                .edit()
                .putString(KEY_CACHED_LIST, LiveTvCache.encode(channels, categories))
                .apply()
        }
    }

    private fun loadCache(): LiveTvCache.DecodedCache? = runCatching {
        val json = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getString(KEY_CACHED_LIST, null)
        LiveTvCache.decode(json)
    }.getOrNull()

    companion object {
        const val LIVE_TV_TROUBLE =
            "Live TV is having trouble right now. Check your connection or try again."
        private const val PREFS_NAME = "live_tv_cache"
        private const val KEY_CACHED_LIST = "cached_list"
        /** One silent retry of a failed channel fetch — see [fetchChannelsWithRetry]. */
        private const val LIVE_TV_FETCH_MAX_ATTEMPTS = 2
        private const val LIVE_TV_FETCH_RETRY_DELAY_MS = 1_000L
    }

    fun onCategorySelected(category: String?) {
        // A category is a different view from Favourites, not a refinement
        // of it — picking one leaves the starred-only grid behind.
        _uiState.update { it.copy(selectedCategory = category, showFavoritesOnly = false) }
    }

    fun onQueryChanged(query: String) {
        _uiState.update { it.copy(query = query) }
    }

    /**
     * E2 slice 1: the Favourites chip owns the grid while it is selected.
     * It is its own view, not a category — turning it on clears the
     * category, and turning it off returns to All. The search still
     * narrows inside it: a query plus Favourites finds the starred channel
     * whose name matches, not the whole starred list.
     */
    fun onFavouritesSelected(show: Boolean) {
        _uiState.update {
            it.copy(showFavoritesOnly = show, selectedCategory = if (show) null else it.selectedCategory)
        }
    }

    /** Stars or unstars the channel; the Room flow above repaints the grid. */
    fun toggleFavorite(channelId: Int) {
        viewModelScope.launch {
            favouritesRepository.toggleFavorite(channelId)
        }
    }

    private var warmJob: Job? = null
    private var lastWarmedHandle: String? = null

    /**
     * Batch C — warm one channel's link in the background, on tap.
     *
     * The tap navigates straight to the player with a cold handle, so the
     * player pays the server's live resolve (~1.6 s for a live channel,
     * measured 2026-11-14) inside "Finding your video". This ask is
     * metadata only (`GET /api/v1/stream?redirect=0`): on a cache miss the
     * server live-resolves the link and banks the answer, so the player's
     * redirector 302s from cache instead. It runs in parallel with the
     * navigation — it never gates it — and a warm that fails is silent:
     * Play still works, it just waits on the first bytes again. Same shape
     * as DetailViewModel.warmScopeLink, and the same guard
     * ([shouldWarmHandle]). No byte seed here — HLS is a live playlist,
     * not a file — and no warm store: the player never calls
     * `resolveStream` at start (it follows the redirector's 302), so the
     * banked server answer is the whole mechanism.
     *
     * NV-3 (Dec 2026): the warm is also the learning signal. A server
     * refusal ([HttpException] — the handle is dead) marks the channel
     * dead, so the grid shows it next time instead of sending another
     * viewer into the player to find out. A transport failure never
     * marks: a dead network is not a dead channel. A warm that succeeds
     * clears the mark, so a recovered channel un-marks itself.
     */
    fun warmChannel(channel: LiveTvChannel) {
        val streamId = channel.streamId
        if (!shouldWarmHandle(streamId, lastWarmedHandle)) return
        warmJob?.cancel()
        warmJob = viewModelScope.launch {
            val warmed = runCatching {
                withTimeout(30_000) { repository.resolveStream(streamId) }
            }
            if (warmed.isSuccess) {
                lastWarmedHandle = streamId
                deadChannelsRepository.clearDead(channel.id)
            } else if (warmed.exceptionOrNull() is HttpException) {
                deadChannelsRepository.markDead(channel.id)
            }
        }
    }

    /**
     * NV-3 (Dec 2026): the tap on a channel the grid already marks dead.
     * It must NOT open the player — that round-trip is what the mark
     * exists to save. Instead it re-presses the same cheap metadata call
     * the warm makes: if the server answers now, the mark clears and the
     * channel plays; if the server still refuses, the mark stays and the
     * screen says so once ([deadNotice]). A transport failure says
     * so too, without marking — the channel may be fine, the network is not.
     */
    fun recheckDeadChannel(channel: LiveTvChannel, onPlay: (streamId: String, title: String) -> Unit) {
        viewModelScope.launch {
            val result = runCatching {
                withTimeout(30_000) { repository.resolveStream(channel.streamId) }
            }
            if (result.isSuccess) {
                deadChannelsRepository.clearDead(channel.id)
                onPlay(channel.streamId, channel.name)
            } else {
                val error = result.exceptionOrNull()
                _uiState.update {
                    it.copy(
                        deadNotice = if (error is HttpException) {
                            "${channel.name} is unavailable right now."
                        } else {
                            "Couldn't check ${channel.name} — check your connection and try again."
                        },
                    )
                }
            }
        }
    }

    /** NV-3: the screen consumed [UiState.deadNotice]; it must not show twice. */
    fun clearDeadNotice() {
        _uiState.update { it.copy(deadNotice = null) }
    }

    /**
     * Live TV is HLS, always: every channel in the registry serves an
     * `.m3u8` playlist (759/759), and the player opens the bare handle
     * through our extensionless redirector — which carries no `.m3u8` for
     * the reader to infer from. Staging the manifest MIME here is what lets
     * the player declare HLS before the first frame instead of opening the
     * playlist with the progressive reader (`UnrecognizedInputFormatException`,
     * Robo #4). Same in-memory-only discipline as the warm: a playback
     * launched any other way simply has no entry and builds as before.
     */
    fun stageLiveChannel(streamId: String) {
        PlayerSessionStore.Instance.stageManifestMime(streamId, MimeTypes.APPLICATION_M3U8)
        // The player must not trust Media3 alone for live-ness: a channel
        // whose HLS playlist carries an end tag reads as VOD with the DVR
        // window as its duration (Discover Pakistan: 2:00:12 + seek bar).
        // The tap stages the live flag next to the MIME; the ticker ORs
        // it with `isCurrentMediaItemLive`.
        PlayerSessionStore.Instance.stageLiveChannel(streamId)
    }
}

/**
 * Video-audit #9 (Nov 2026): the registry can file one channel twice, and
 * the grid then shows it twice. A repeat row is the same channel id, or —
 * when the id itself is missing — the same name in the same language:
 * "Al Jazeera English" and "Al Jazeera Arabic" are two channels that share
 * a prefix and a logo, so the name is never a dedup key on its own (the
 * pair must survive; see [LiveTvChannelCard]'s two-line name). The first
 * row wins, so the order the server sent is kept. Pure, so the fixture
 * pins it in a unit test.
 */
internal fun deduplicateLiveTvChannels(channels: List<LiveTvChannel>): List<LiveTvChannel> {
    val seenIds = mutableSetOf<Int>()
    val seenNameless = mutableSetOf<String>()
    return channels.filter { channel ->
        if (channel.id != 0) {
            seenIds.add(channel.id)
        } else {
            seenNameless.add("${channel.name.trim().lowercase()}|${channel.language.trim().lowercase()}")
        }
    }
}

/**
 * Live TV review D2: the search matches the name, the language (code and
 * label — "ur" and "Urdu" both answer "urdu"), the country (code and
 * label — "PK" and "Pakistan" both answer "pakistan"), and the category
 * ("sports" answers the Sports chip's channels). Pure, so the 759-row
 * fixture pins it in a unit test.
 */
internal fun liveTvChannelMatches(channel: LiveTvChannel, needle: String): Boolean {
    if (needle.isEmpty()) return true
    val haystacks = listOfNotNull(
        channel.name,
        channel.language,
        languageLabel(channel.language),
        channel.country,
        countryLabel(channel.country),
        channel.category,
        categoryLabel(channel.category),
    )
    return haystacks.any { it.lowercase().contains(needle) }
}

/**
 * Live TV review D5: the cached list's age in viewer words — "just now",
 * "5 minutes ago", "3 hours ago", "2 days ago". A future timestamp (clock
 * skew) reads as "just now"; anything older than a week reads as "more
 * than a week ago". Pure, so the boundaries are pinned in a unit test.
 */
internal fun formatCacheAge(savedAtMillis: Long, nowMillis: Long): String {
    val diff = nowMillis - savedAtMillis
    if (diff < 60_000L) return "just now"
    val minutes = diff / 60_000L
    if (minutes < 60) return if (minutes == 1L) "1 minute ago" else "$minutes minutes ago"
    val hours = minutes / 60
    if (hours < 24) return if (hours == 1L) "1 hour ago" else "$hours hours ago"
    val days = hours / 24
    if (days < 7) return if (days == 1L) "1 day ago" else "$days days ago"
    return "more than a week ago"
}
