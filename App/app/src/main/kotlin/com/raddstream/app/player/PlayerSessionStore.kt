package com.raddstream.app.player

import com.raddstream.app.player.audio.AudioEnhancementSettings
import com.raddstream.app.player.recipe.RecipePlan
import kotlinx.coroutines.channels.BufferOverflow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * One playhead reading in TIME, published by the player for the cache engine to convert into a byte
 * offset. Deliberately tiny: it carries our redirector address (the same [CacheSessionKey.url] the
 * affordance already keys on) plus the position/duration the engine needs — no provenance, no byte
 * math here. The wiring layer owns turning this into [com.raddstream.app.data.cache.CoverageMapping]
 * bytes.
 */
data class PlayheadTick(val url: String, val positionMs: Long, val durationMs: Long)

/**
 * In-process junction between [PlaybackService] (owns the ExoPlayer) and PlayerViewModel
 * (owns the UI state). The service and the UI live in the SAME process (no `android:process`
 * on the service in AndroidManifest.xml), so a plain observable store is the simplest
 * Media3-idiomatic way to share the PlayBundle and the failover narration without
 * serializing it through Intent extras.
 *
 * The ViewModel is created by Hilt; this store is deliberately a process singleton exposed
 * via [Companion.Instance] so the service can read it WITHOUT any new Hilt module
 * (the di package belongs to another agent — see HANDOFF_appplayer.md if a real binding is wanted).
 * Tests construct their own instance.
 */
class PlayerSessionStore(
    val offsetReporter: OffsetReporter = DeferredOffsetReporter(),
    val learnedOffsets: LearnedOffsetStore = LearnedOffsetStore(),
) {

    private val _bundle = MutableStateFlow<PlaybackBundle?>(null)
    val bundle: StateFlow<PlaybackBundle?> = _bundle.asStateFlow()

    private val _activeRenditionIndex = MutableStateFlow(-1)
    val activeRenditionIndex: StateFlow<Int> = _activeRenditionIndex.asStateFlow()

    private val _failoverLog = MutableStateFlow<List<FailoverRecord>>(emptyList())
    val failoverLog: StateFlow<List<FailoverRecord>> = _failoverLog.asStateFlow()

    /** "Settled on ..." banner content; null = silent start. */
    private val _settledBanner = MutableStateFlow<String?>(null)
    val settledBanner: StateFlow<String?> = _settledBanner.asStateFlow()

    /** Set by the service when playback fully died; UI shows retry / keep-on-device actions. */
    private val _giveUp = MutableStateFlow<Pair<String, HandoffWhy>?>(null)
    val giveUp: StateFlow<Pair<String, HandoffWhy>?> = _giveUp.asStateFlow()

    /**
     * Session 155 (S2): the last Media3 error recorded before a first frame
     * landed, if any — the exact code + first line the service's
     * `summarize` produced (e.g. "ERROR_CODE_IO_NETWORK_CONNECTION_TIMEOUT
     * ..."). Null once playback starts or a new load begins, so a give-up
     * never reports a stale failure. The player ViewModel reads this when
     * its start deadline gives up, so the server's `failed` report names
     * the cause instead of only the timeout — the device test returns no
     * logcat, so this is the only copy of the error that leaves the phone.
     */
    private val _lastStartError = MutableStateFlow<String?>(null)
    val lastStartError: StateFlow<String?> = _lastStartError.asStateFlow()

    /** Keep one start error for the give-up report; blank clears. */
    fun recordStartError(summary: String?) {
        _lastStartError.value = summary?.takeIf { it.isNotBlank() }
    }

    fun clearStartError() {
        _lastStartError.value = null
    }

    /**
     * H4 R7: a mid-playback failure the player ViewModel has not reported yet — the handle that
     * died AFTER the first frame, the failure class the server strikes on, and the human summary
     * for the report's error field. One-shot: the ViewModel consumes and clears it once, so a
     * report is sent exactly once per abandoned rendition. A hop that later succeeds does not
     * retract it, because the abandoned copy really did die; the next press must not re-serve it.
     * The service writes it (it owns the player error); the ViewModel reads it (it owns the
     * report call) — the same split as `lastStartError`.
     */
    data class MidPlaybackFailure(
        val handle: String,
        val failureClass: String,
        val summary: String,
    )

    private val _midPlaybackFailure = MutableStateFlow<MidPlaybackFailure?>(null)
    val midPlaybackFailure: StateFlow<MidPlaybackFailure?> = _midPlaybackFailure.asStateFlow()

    fun recordMidPlaybackFailure(handle: String, failureClass: String, summary: String) {
        val cleanHandle = handle.trim().takeIf { it.isNotEmpty() } ?: return
        val cleanClass = failureClass.trim().takeIf { it.isNotEmpty() } ?: return
        _midPlaybackFailure.value = MidPlaybackFailure(cleanHandle, cleanClass, summary)
    }

    fun clearMidPlaybackFailure() {
        _midPlaybackFailure.value = null
    }

    /** The active file ended and continuing needs UI/app involvement (next episode flow). */
    private val _nextEpisode = MutableStateFlow<NextEpisodeAction?>(null)
    val nextEpisode: StateFlow<NextEpisodeAction?> = _nextEpisode.asStateFlow()

    /**
     * The playhead tap the offline cache engine reads to buffer ahead of playback. Drop-oldest with
     * a one-slot buffer: a fast player never needs to queue history, and a slow engine consumer must
     * not be fed stale positions. [reportPlayhead] is the minimal public hook the player calls.
     */
    private val _playhead = MutableSharedFlow<PlayheadTick>(
        replay = 0,
        extraBufferCapacity = 1,
        onBufferOverflow = BufferOverflow.DROP_OLDEST,
    )
    val playhead: SharedFlow<PlayheadTick> = _playhead.asSharedFlow()

    fun reportPlayhead(url: String?, positionMs: Long, durationMs: Long) {
        val clean = url?.trim()?.takeIf { it.isNotEmpty() } ?: return
        _playhead.tryEmit(PlayheadTick(clean, positionMs.coerceAtLeast(0L), durationMs.coerceAtLeast(0L)))
    }

    /**
     * The rung Auto is currently playing, mirrored for the UI. Null when Auto is not armed
     * (a hand-picked band, or a deep-linked title with no staged ladder), which is exactly
     * when the top bar must NOT show an Auto label.
     */
    private val _autoBand = MutableStateFlow<String?>(null)
    val autoBand: StateFlow<String?> = _autoBand.asStateFlow()

    fun setAutoBand(band: String?) {
        _autoBand.value = band?.takeIf { it.isNotBlank() }
    }

    /**
     * MX idea #3: the video decoder mode the player is built with. The
     * viewer's persisted choice lands here (the ViewModel loads it), a tap
     * on the top-bar chip writes here, and a decode failover writes here —
     * the service builds and rebuilds its player from this one value, so
     * there is never a second opinion about which decoder is in use.
     * Hardware is the default: nothing has opted into software yet.
     */
    private val _decoderMode = MutableStateFlow(DecoderMode.HARDWARE)
    val decoderMode: StateFlow<DecoderMode> = _decoderMode.asStateFlow()

    fun setDecoderMode(mode: DecoderMode) {
        _decoderMode.value = mode
    }

    /**
     * MX idea #8: the audio enhancement the processor is applying right
     * now — the boost excess (the part of the level above unity, 1..2) and
     * the equalizer state. The ViewModel writes it whenever the level, the
     * user's volume or the EQ moves; the service collects it and pushes it
     * into the processor live, so a slider move needs no rebuild and a
     * rebuild never loses the mix. The decoder-mode pattern exactly: one
     * value, one flow, no second opinion.
     */
    private val _audioEnhancement = MutableStateFlow(AudioEnhancementSettings.DEFAULT)
    val audioEnhancement: StateFlow<AudioEnhancementSettings> = _audioEnhancement.asStateFlow()

    fun setAudioEnhancement(settings: AudioEnhancementSettings) {
        _audioEnhancement.value = settings
    }

    /**
     * REA #3 (VLC, Nov 2026): the audio sync offset in milliseconds;
     * positive = sound later than the picture, matching the subtitle
     * convention. The ViewModel writes it whenever the viewer moves the
     * sync sheet; the service collects it and pushes it into the delay
     * processor live, so a slider move needs no rebuild and a rebuild
     * never loses the offset. The decoder-mode pattern exactly: one
     * value, one flow, no second opinion.
     */
    private val _audioDelayMs = MutableStateFlow(0L)
    val audioDelayMs: StateFlow<Long> = _audioDelayMs.asStateFlow()

    fun setAudioDelayMs(delayMs: Long) {
        _audioDelayMs.value = delayMs
    }

    /**
     * MX idea #3: the chosen decoder could not decode this rendition, so
     * the player fell back to the other mode once. The settled banner is
     * the screen's own 5s transient — the same one Auto's quality moves
     * use — and it says what happened in plain words: which decoder
     * failed, and that playback continues in the other one.
     */
    fun announceDecoderFallback(mode: DecoderMode) {
        _settledBanner.value = when (mode) {
            DecoderMode.HARDWARE -> "Software decoding failed — switched to hardware decoding"
            DecoderMode.SOFTWARE -> "Hardware decoding failed — switched to software decoding"
        }
    }

    // ── MX #9 (Cast) ─────────────────────────────────────────────────────

    // True while playback is on a Cast receiver. The service is the writer:
    // it flips this when the session hands playback over and back.
    private val _castIsCasting = MutableStateFlow(false)
    val castIsCasting: StateFlow<Boolean> = _castIsCasting.asStateFlow()

    // The receiver's friendly name while casting, null otherwise — the
    // banner names the TV, never a device id.
    private val _castDeviceName = MutableStateFlow<String?>(null)
    val castDeviceName: StateFlow<String?> = _castDeviceName.asStateFlow()

    // Whether casting is allowed right now: the server's chromecast flag
    // AND the player not being locked. The ViewModel is the writer — it
    // recomputes this on every lock change and every flag change, so a
    // locked player never offers Cast and a parent turning Kids Lock on
    // mid-cast pulls playback home.
    private val _castAllowed = MutableStateFlow(false)
    val castAllowed: StateFlow<Boolean> = _castAllowed.asStateFlow()

    /** MX #9 — the service records the transfer state after each hop. */
    fun setCastState(casting: Boolean, deviceName: String?) {
        _castIsCasting.value = casting
        _castDeviceName.value = if (casting) deviceName else null
    }

    /** MX #9 — the ViewModel's answer for whether the button may show. */
    fun setCastAllowed(allowed: Boolean) {
        _castAllowed.value = allowed
    }

    /**
     * MX #9 — the banner that says playback moved to the TV. A raw string,
     * like [announceDecoderFallback]: the settled banner is the one place
     * that may hold a composed sentence (the copy test ratchets
     * PlayerScreen.kt, not the store).
     */
    fun announceCastStarted(deviceName: String?) {
        val target = deviceName?.takeIf { it.isNotBlank() } ?: "TV"
        _settledBanner.value = "Casting to $target"
    }

    /** MX #9 — the banner that says playback is back on this phone. */
    fun announceCastEnded() {
        _settledBanner.value = "Back on this device"
    }

    /**
     * MX #9 — the banner that says the receiver failed and playback came
     * home. The why is unknowable from the sender side (CORS, a dead host,
     * a receiver error all surface the same way), so the sentence says
     * what happened and where playback is now, nothing more.
     */
    fun announceCastFailed() {
        _settledBanner.value = "Couldn't play on TV — playing here"
    }

    /**
     * MX #9 — the banner that says the transfer was refused and why.
     * Refusals never become errors: the viewer stays local, watching.
     */
    fun announceCastRefused(reason: CastRefusalReason) {
        _settledBanner.value = when (reason) {
            CastRefusalReason.NOT_ALLOWED -> "Casting is not available while locked"
            CastRefusalReason.NO_SESSION -> "No Cast device found"
            CastRefusalReason.NO_PLAY_URL -> "This title cannot be cast"
            CastRefusalReason.EXPIRED_LINK -> "This link expired — try playing it again"
        }
    }

    /**
     * The viewer's live subtitle sync in milliseconds; positive = text later. Written by the
     * screen on every slider step and read on the playback thread by the decoder wrapper the
     * service installs ([com.raddstream.app.player.subtitles.OffsetSubtitleDecoderFactory]),
     * so it is deliberately volatile rather than flow-shaped: the renderer needs the value,
     * not a notification. The custom SRT/VTT overlay reads the same number from the UI state.
     */
    @Volatile
    var subtitleOffsetMs: Long = 0L

    /** Load requests posted by the ViewModel, consumed by the service via [currentRequest]. */
    private val _loadRequest = MutableStateFlow<LoadRequest?>(null)
    val loadRequest: StateFlow<LoadRequest?> = _loadRequest.asStateFlow()

    /**
     * The one Auto-quality picture, shared on purpose: the service feeds it measured
     * transfers and asks it which rung to play, the ViewModel only reads [currentBand] and
     * [estimateBps] to label the top bar. Two players would mean two estimates and two
     * opinions about the same network, which is how a quality switch oscillates.
     */
    val autoQuality = AutoQualityDirector()

    data class LoadRequest(
        val nonce: Long,
        val resumePositionMs: Long,
        val startOverrideMs: Long?,
        val title: String,
    )

    fun requestLoad(title: String, resumePositionMs: Long = 0, startOverrideMs: Long? = null) {
        _loadRequest.value = LoadRequest(System.nanoTime(), resumePositionMs, startOverrideMs, title)
    }

    fun awaitNextEpisode(action: NextEpisodeAction) {
        _nextEpisode.value = action
    }

    fun clearNextEpisode() {
        _nextEpisode.value = null
    }

    fun installBundle(newBundle: PlaybackBundle) {
        _bundle.value = newBundle
        _failoverLog.value = emptyList()
        _giveUp.value = null
        _nextEpisode.value = null
        _activeRenditionIndex.value = -1
        _settledBanner.value = null
        // A new bundle is a new network picture and a new ladder; carry neither over.
        _autoBand.value = null
    }

    fun renditions(): List<PlaybackRendition> = _bundle.value?.renditions.orEmpty()

    fun activeRendition(): PlaybackRendition? = renditions().getOrNull(_activeRenditionIndex.value)

    /**
     * Swap one rendition in place after Auto moved the playback to another rung of the SAME
     * ladder. Index-preserving on purpose: the failover plan, the cache session and the
     * resume position all key off the position in the list, and a rung change must not look
     * like a candidate change to any of them.
     */
    fun replaceRendition(index: Int, rendition: PlaybackRendition) {
        val b = _bundle.value ?: return
        val list = b.renditions
        if (index !in list.indices) return
        _bundle.value = b.copy(renditions = list.toMutableList().also { it[index] = rendition })
    }

    fun setActiveIndex(index: Int, announceSettled: Boolean = false) {
        _activeRenditionIndex.value = index
        if (announceSettled) {
            val r = activeRendition()
            // Dev-cleanup (Nov 2026): the banner names what is playing and nothing else —
            // the failover count is operator history, not viewer copy; it lives in the
            // failover log only.
            _settledBanner.value = r?.displayLabel()?.let { label -> "Playing: $label" }
        }
    }

    fun appendFailover(records: List<FailoverRecord>) {
        _failoverLog.value = _failoverLog.value + records
    }

    fun resetFailoverLog() {
        _failoverLog.value = emptyList()
    }

    fun markGaveUp(reason: String, why: HandoffWhy) {
        _giveUp.value = reason to why
    }

    /**
     * Hybrid recipe engine (10 Dec 2026): the service asks the player
     * screen's ViewModel for a mid-play re-mint. The service owns the
     * failover machine and knows the URL expired, but it holds no API
     * client (no Hilt in the service) — the ViewModel does, so the
     * request crosses the store as a one-shot signal and the ViewModel
     * re-runs the recipe, swaps the fresh URL into the rendition, and
     * re-loads at the saved position. One-shot, not state: a replayed
     * signal would re-mint a URL that already plays.
     */
    data class RecipeRemintRequest(
        val plan: RecipePlan,
        val index: Int,
        val positionMs: Long,
    )

    private val _recipeRemintRequests =
        MutableSharedFlow<RecipeRemintRequest>(extraBufferCapacity = 1, onBufferOverflow = BufferOverflow.DROP_OLDEST)
    val recipeRemintRequests: SharedFlow<RecipeRemintRequest> = _recipeRemintRequests.asSharedFlow()

    fun requestRecipeRemint(plan: RecipePlan, index: Int, positionMs: Long) {
        _recipeRemintRequests.tryEmit(RecipeRemintRequest(plan, index, positionMs))
    }

    fun clearGaveUp() {
        _giveUp.value = null
    }

    fun clearSettledBanner() {
        _settledBanner.value = null
    }

    /**
     * Hate-audit H9: Auto moved the band mid-title — say so once, briefly.
     * The settled banner is the screen's own 5s transient; a hand-picked
     * switch never calls this, so it only ever fires for Auto's own moves.
     */
    fun announceQualityChange(band: String) {
        _settledBanner.value = "Quality changed to $band"
    }

    /** Cache boundary identity for the current rendition (see CacheContract.kt). */
    fun cacheKey(): CacheSessionKey? {
        val b = _bundle.value ?: return null
        val r = activeRendition() ?: return null
        val url = r.playback.playUrl ?: return null
        if (url.isBlank()) return null
        return CacheSessionKey(
            renditionKey = "${b.session.id ?: "s"}-${r.releaseId}-${r.rank}",
            url = url,
        )
    }

    companion object {
        /** Process-wide instance used by the service and the screen's ViewModel. */
        val Instance: PlayerSessionStore by lazy { PlayerSessionStore() }

        /** A handful of open titles is all the staging a back-navigation ever needs. */
        const val MAX_STAGED_FAILOVERS = 24

        /**
         * How many launched addresses remember which work they are. Bigger than the failover
         * cap on purpose: one whole quality ladder is a dozen handles, and an eviction here
         * only costs the resume point of a title the viewer stopped opening.
         */
        const val MAX_STAGED_SCOPES = 96
    }

    /**
     * The silent runner-ups of the rung a playback is about to start from, staged by
     * the detail screen and read by the player.
     *
     * WHY HERE AND NOT IN THE NAVIGATION ROUTE: the route stays one opaque handle
     * (`player/{streamId}/{title}`), so a ladder of handles never enters the back
     * stack, saved state, a `radd://` deep link or a log. Handles only, in memory
     * only, on the main thread only — nothing here survives a process death, and a
     * deep-linked playback simply starts with no runner-ups, exactly as before.
     */
    private val stagedFailovers = LinkedHashMap<String, List<String>>()

    fun stageFailover(streamId: String, handles: List<String>) {
        if (streamId.isBlank()) return
        val clean = handles.filter { it.isNotBlank() && it != streamId }
        stagedFailovers.remove(streamId)
        if (clean.isNotEmpty()) stagedFailovers[streamId] = clean
        while (stagedFailovers.size > MAX_STAGED_FAILOVERS) {
            stagedFailovers.remove(stagedFailovers.keys.first())
        }
    }

    /** Read without consuming: re-opening the same rung still gets its runner-ups. */
    fun peekFailover(streamId: String): List<String> = stagedFailovers[streamId].orEmpty()

    /**
     * The manifest MIME a launched handle's bytes are, staged by the Live TV
     * screen next to the runner-ups of the launched rung and read by the
     * player when it opens the handle.
     *
     * WHY: every address this app plays is our own extensionless redirector,
     * and the reader is picked before the 302 is followed — so a Live TV
     * channel, which is always an HLS playlist (759/759 in the registry),
     * arrives at the player with nothing on it that says HLS, and the
     * progressive reader meets `#EXTM3U` where an MP4 box should be
     * (`UnrecognizedInputFormatException`, Robo #4). The MIME travels with
     * the handle instead of being guessed from an address that cannot
     * carry it; [PlaybackMediaItemFactory.manifestMimeType] normalises it
     * to the Media3 constant on the way out.
     *
     * Same discipline as [stageFailover]: in memory only, nothing survives a
     * process death. A playback launched any other way simply has no entry,
     * so it builds exactly as before — a bare movie handle stays progressive.
     */
    private val stagedManifestMimes = LinkedHashMap<String, String>()

    fun stageManifestMime(streamId: String, mimeType: String) {
        if (streamId.isBlank() || mimeType.isBlank()) return
        stagedManifestMimes.remove(streamId)
        stagedManifestMimes[streamId] = mimeType.trim()
        while (stagedManifestMimes.size > MAX_STAGED_FAILOVERS) {
            stagedManifestMimes.remove(stagedManifestMimes.keys.first())
        }
    }

    /** Read without consuming: re-opening the same channel still declares HLS. */
    fun peekManifestMime(streamId: String): String? = stagedManifestMimes[streamId]

    /**
     * The handles the Live TV screen staged as live channels. A channel's
     * HLS playlist can carry an end tag (a closed DVR window), so Media3's
     * `isCurrentMediaItemLive` reads false and the player shows the window
     * length (Discover Pakistan: 2:00:12) as a VOD duration with a seek bar.
     * The tap knows it is a channel before the first frame, so the flag
     * travels with the handle the same way the manifest MIME does — the
     * ticker ORs it with the Media3 value, and the duration/seek UI gates
     * on the result. Same discipline as [stageManifestMime]: in memory
     * only, nothing survives a process death. A handle with no entry — a
     * movie, a deep link — is not live, so it builds exactly as before.
     */
    private val stagedLiveChannels = LinkedHashSet<String>()

    fun stageLiveChannel(streamId: String) {
        if (streamId.isBlank()) return
        stagedLiveChannels.remove(streamId)
        stagedLiveChannels.add(streamId)
        while (stagedLiveChannels.size > MAX_STAGED_FAILOVERS) {
            stagedLiveChannels.remove(stagedLiveChannels.first())
        }
    }

    /** Read without consuming: re-opening the same channel is still live. */
    fun isLiveChannel(streamId: String): Boolean = stagedLiveChannels.contains(streamId)

    /**
     * The print's coverage — the episode boundaries and chapter titles — staged by the
     * detail screen next to the runner-ups of the launched rung and read by the player
     * when it opens the handle.
     *
     * Same discipline as [stageFailover]: in memory only, nothing survives a process
     * death. Only the v2 bundle carries this data (the v1 detail never serves the
     * offsets), so a playback launched the old way simply has no coverage, exactly as
     * before — the scrubber draws no ticks and the packed-file logic falls back to
     * the learned offsets it already keeps.
     */
    private val stagedCoverages = LinkedHashMap<String, Coverage>()

    fun stageCoverage(streamId: String, coverage: Coverage) {
        if (streamId.isBlank()) return
        stagedCoverages.remove(streamId)
        if (coverage.episodes.isNotEmpty() || coverage.offsetSeconds != null) {
            stagedCoverages[streamId] = coverage
        }
        while (stagedCoverages.size > MAX_STAGED_FAILOVERS) {
            stagedCoverages.remove(stagedCoverages.keys.first())
        }
    }

    /** Read without consuming: re-opening the same rung still gets its chapters. */
    fun peekCoverage(streamId: String): Coverage? = stagedCoverages[streamId]

    /**
     * The subtitle tracks the server harvested for a rendition (Gap A3),
     * staged by the detail screen next to the coverage of the launched
     * rung and read by the player when it opens the handle.
     *
     * Same discipline as [stageCoverage]: in memory only, nothing survives
     * a process death. Only the v2 bundle carries this data, so a playback
     * launched the old way simply has no tracks, exactly as before.
     */
    private val stagedTracks = LinkedHashMap<String, List<SubtitleTrackInfo>>()

    fun stageTracks(streamId: String, tracks: List<SubtitleTrackInfo>) {
        if (streamId.isBlank()) return
        stagedTracks.remove(streamId)
        if (tracks.isNotEmpty()) stagedTracks[streamId] = tracks
        while (stagedTracks.size > MAX_STAGED_FAILOVERS) {
            stagedTracks.remove(stagedTracks.keys.first())
        }
    }

    /** Read without consuming: re-opening the same rung still gets its tracks. */
    fun peekTracks(streamId: String): List<SubtitleTrackInfo> = stagedTracks[streamId].orEmpty()

    /**
     * G1 (9 Dec 2026): the per-URL request headers the server served for
     * a rendition, staged by the detail screen next to the coverage and
     * tracks of the launched rung and read by the player when it opens
     * the handle.
     *
     * Same discipline as [stageTracks]: in memory only, nothing survives
     * a process death. Only the v2 bundle carries this data, so a playback
     * launched the old way simply has no headers, exactly as before.
     * A backup hop keeps its own rendition's headers (it only rewrites
     * the address), so only the launched handle needs staging.
     */
    private val stagedHeaders = LinkedHashMap<String, Map<String, String>>()

    fun stageHeaders(streamId: String, headers: Map<String, String>) {
        if (streamId.isBlank()) return
        stagedHeaders.remove(streamId)
        if (headers.isNotEmpty()) stagedHeaders[streamId] = headers
        while (stagedHeaders.size > MAX_STAGED_FAILOVERS) {
            stagedHeaders.remove(stagedHeaders.keys.first())
        }
    }

    /** Read without consuming: re-opening the same rung still gets its headers. */
    fun peekHeaders(streamId: String): Map<String, String> = stagedHeaders[streamId].orEmpty()

    /**
     * The Skip Intro / Skip Recap windows (MX #4) the server served for this
     * print, staged by the detail screen next to the coverage of the
     * launched rung and read by the player when it opens the handle.
     *
     * Same discipline as [stageCoverage]: in memory only, nothing survives
     * a process death. Only the v2 bundle carries this data, so a playback
     * launched the old way simply has no segments, exactly as before — no
     * button, never a guessed jump.
     */
    private val stagedSegments = LinkedHashMap<String, List<MediaSegment>>()

    fun stageSegments(streamId: String, segments: List<MediaSegment>) {
        if (streamId.isBlank()) return
        stagedSegments.remove(streamId)
        if (segments.isNotEmpty()) stagedSegments[streamId] = segments
        while (stagedSegments.size > MAX_STAGED_FAILOVERS) {
            stagedSegments.remove(stagedSegments.keys.first())
        }
    }

    /** Read without consuming: re-opening the same rung still gets its windows. */
    fun peekSegments(streamId: String): List<MediaSegment> = stagedSegments[streamId].orEmpty()

    /**
     * Hybrid recipe engine (10 Dec 2026): the ranked recipe plan for a
     * recipe-minted playback, staged by the detail screen next to the
     * coverage of the launched rung and read by the player when it opens
     * the key — so a mid-play expiry re-mints the SAME recipe instead of
     * re-pressing a URL whose window already closed.
     *
     * Same discipline as [stageCoverage]: in memory only, nothing survives
     * a process death. Only a recipe playback stages a plan, so every
     * other path simply has none, exactly as before.
     */
    private val stagedRecipePlans = LinkedHashMap<String, RecipePlan>()

    fun stageRecipePlan(key: String, plan: RecipePlan) {
        if (key.isBlank()) return
        stagedRecipePlans.remove(key)
        stagedRecipePlans[key] = plan
        while (stagedRecipePlans.size > MAX_STAGED_FAILOVERS) {
            stagedRecipePlans.remove(stagedRecipePlans.keys.first())
        }
    }

    /** Read without consuming: re-opening the same key still gets its plan. */
    fun peekRecipePlan(key: String): RecipePlan? = stagedRecipePlans[key]

    /**
     * The rung list Auto may move along, staged by the detail screen next to the runner-ups
     * of the launched rung and read by the service when it arms [autoQuality].
     *
     * Same discipline as [stageFailover]: bands and handles only, in memory only, nothing
     * survives a process death. A deep-linked playback simply has no ladder, so Auto has
     * nowhere to move and stays silent rather than inventing a rung.
     */
    private val stagedAutoLadders = LinkedHashMap<String, AutoLadderPlan>()

    fun stageAutoLadder(
        streamId: String,
        rungs: List<LadderRung>,
        startBand: String?,
        auto: Boolean,
        explicitStart: Boolean = false,
    ) {
        if (streamId.isBlank()) return
        val usable = rungs.filter { it.usable }.distinctBy { it.band }
        stagedAutoLadders.remove(streamId)
        if (usable.isNotEmpty()) {
            stagedAutoLadders[streamId] =
                AutoLadderPlan(usable, startBand?.takeIf { it.isNotBlank() }, auto, explicitStart = explicitStart)
        }
        while (stagedAutoLadders.size > MAX_STAGED_FAILOVERS) {
            stagedAutoLadders.remove(stagedAutoLadders.keys.first())
        }
    }

    fun peekAutoLadder(streamId: String?): AutoLadderPlan? =
        streamId?.trim()?.takeIf { it.isNotEmpty() }?.let { stagedAutoLadders[it] }

    /** One scope's rung list, the rung playback starts on, and whether Auto owns the choice. */
    data class AutoLadderPlan(
        val rungs: List<LadderRung>,
        val startBand: String?,
        val auto: Boolean,
        /** The rung the server called best-and-playable — what choosing "Auto" means here. */
        val autoBand: String? = null,
        /**
         * Frame-audit P2 (29 Nov 2026): true when the start band came from an
         * explicit tap — a Detail quality chip or an in-player rung tap — so
         * Data Saver must NOT silently cap it down to 480p. An explicit
         * choice outranks the saver; only Auto's own pick may be capped.
         */
        val explicitStart: Boolean = false,
    )

    /**
     * Which work a launched rung actually is, in the ONLY form the sync account accepts: the
     * handle the server minted, plus the scope the viewer asked for. Staged by the detail
     * screen beside [stageFailover], read by the player when it reports a position or looks
     * up a resume point from another device.
     *
     * Same discipline as the ladder staging, on purpose: handles only, in memory only, nothing
     * here survives a process death, and a playback that was deep-linked simply has no entry —
     * so it syncs nothing rather than guessing which work a bare stream handle belongs to.
     * A raw work key is NOT staged here: it can name a source site, and this map's values are
     * the only legal way to point at a work on the account surface.
     */
    private val stagedWorkRefs = LinkedHashMap<String, SyncScope>()

    fun stageWorkRef(streamId: String, scope: SyncScope?) {
        if (streamId.isBlank() || scope == null) return
        stagedWorkRefs.remove(streamId)
        stagedWorkRefs[streamId] = scope
        while (stagedWorkRefs.size > MAX_STAGED_SCOPES) {
            stagedWorkRefs.remove(stagedWorkRefs.keys.first())
        }
    }

    fun peekWorkRef(streamId: String?): SyncScope? =
        streamId?.trim()?.takeIf { it.isNotEmpty() }?.let { stagedWorkRefs[it] }

    /**
     * D-35: the title's display metadata, staged by the detail screen beside the
     * sync scope and read by the player when it opens the handle — the loading
     * state shows the poster, never a black void; the TopBar subtitle prints the
     * year; the pause strip shows the cast. Same discipline as the scope staging:
     * handles only, in memory only, nothing survives a process death, and a
     * deep-linked playback simply has no entry, so it shows no poster rather than
     * guessing one. Cast names arrive already parsed (`parseCastNames`, cap 12).
     */
    private val stagedTitleMeta = LinkedHashMap<String, TitleMeta>()

    fun stageTitleMeta(streamId: String, meta: TitleMeta?) {
        if (streamId.isBlank() || meta == null) return
        stagedTitleMeta.remove(streamId)
        stagedTitleMeta[streamId] = meta
        while (stagedTitleMeta.size > MAX_STAGED_SCOPES) {
            stagedTitleMeta.remove(stagedTitleMeta.keys.first())
        }
    }

    fun peekTitleMeta(streamId: String?): TitleMeta? =
        streamId?.trim()?.takeIf { it.isNotEmpty() }?.let { stagedTitleMeta[it] }

    /** The title metadata for what is currently playing, or null when nothing was staged. */
    fun currentTitleMeta(): TitleMeta? = peekTitleMeta(activeRendition()?.playback?.streamId)

    /** Display metadata for one title: poster, year, cast — nothing that identifies a host. */
    data class TitleMeta(
        val posterUrl: String?,
        val year: Int?,
        val castNames: List<String>,
    )

    /**
     * A pasted direct video link, staged by the search screen under a one-time
     * opaque key and read by the player when it opens that key.
     *
     * WHY HERE AND NOT IN THE NAVIGATION ROUTE: the route stays one opaque
     * handle (`player/{streamId}/{title}`), so a viewer's pasted address never
     * enters the back stack, saved state, a `radd://` deep link or a log — see
     * [Screen.Player] for the rule. The key is `direct-<uuid>`; the address
     * lives in memory only, under the same cap as the failover staging, and a
     * playback that was deep-linked simply has no entry, so it resolves the
     * key against the redirector exactly as an unknown handle would.
     */
    private val stagedDirectUrls = LinkedHashMap<String, String>()

    fun stageDirectUrl(url: String): String {
        val clean = url.trim()
        require(clean.isNotBlank()) { "stageDirectUrl needs a non-blank url" }
        val key = "direct-" + java.util.UUID.randomUUID().toString()
        stagedDirectUrls[key] = clean
        while (stagedDirectUrls.size > MAX_STAGED_FAILOVERS) {
            stagedDirectUrls.remove(stagedDirectUrls.keys.first())
        }
        return key
    }

    /** Read without consuming: re-opening the same key still gets its address. */
    fun peekDirectUrl(key: String?): String? =
        key?.trim()?.takeIf { it.isNotBlank() }?.let { stagedDirectUrls[it] }

    /** The scope the viewer is currently watching, or null when nothing was staged. */
    fun currentSyncScope(): SyncScope? = peekWorkRef(activeRendition()?.playback?.streamId)

    /** One work, one scope: what a resume point is actually about. */
    data class SyncScope(
        val workRef: String,
        val season: Int,
        val episode: Int,
        /**
         * The catalog row this scope names. Staged beside [workRef] so the player can plan
         * the NEXT episode (its ladder lives behind this id) without re-deriving a work from
         * a title. 0 = the caller could not name one; the player then plans nothing.
         */
        val postId: Int = 0,
        /** `posts.content_type`; series-like values arm auto-advance and binge pre-caching. */
        val workType: String? = null,
    )
}
