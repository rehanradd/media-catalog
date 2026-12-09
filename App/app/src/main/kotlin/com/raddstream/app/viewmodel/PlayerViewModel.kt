package com.raddstream.app.viewmodel

import android.content.ComponentName
import android.content.Context
import android.net.Uri
import android.os.SystemClock
import android.util.Log
import androidx.annotation.OptIn
import androidx.core.content.ContextCompat
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import androidx.media3.common.C
import androidx.media3.common.Format
import androidx.media3.common.PlaybackParameters
import androidx.media3.common.Player
import androidx.media3.common.TrackSelectionOverride
import androidx.media3.common.Tracks
import androidx.media3.common.VideoSize
import androidx.media3.common.util.UnstableApi
import androidx.media3.session.MediaController
import androidx.media3.session.SessionToken
import androidx.compose.ui.geometry.Offset
import com.raddstream.app.brand.Brand
import com.raddstream.app.player.AbRepeat
import com.raddstream.app.player.AspectMode
import com.raddstream.app.player.AudioBoostUi
import com.raddstream.app.player.audio.AudioEnhancementSettings
import com.raddstream.app.player.audio.EqPresets
import com.raddstream.app.player.audio.EqState
import com.raddstream.app.player.activeSegment
import com.raddstream.app.player.skipTargetMs
import com.raddstream.app.player.AudioTrackMatcher
import com.raddstream.app.player.AudioTrackPolicy
import com.raddstream.app.player.AudioTrackRow
import com.raddstream.app.player.AutoDefaultQuality
import com.raddstream.app.player.AutoplayCountdown
import com.raddstream.app.player.BingePrefetchPlanner
import com.raddstream.app.player.BingePreloadDecision
import com.raddstream.app.player.BundleSubtitleFiles
import com.raddstream.app.player.BundleSubtitleOption
import com.raddstream.app.player.SubtitleHeaderProvider
import com.raddstream.app.player.bundleSubtitleOptions
import com.raddstream.app.player.CacheAffordance
import com.raddstream.app.player.CacheSessionKey
import com.raddstream.app.player.PreviewRequest
import com.raddstream.app.player.CacheEngineHolder
import com.raddstream.app.player.CacheSnapshot
import com.raddstream.app.player.CacheState
import com.raddstream.app.player.CalibrationState
import com.raddstream.app.player.CastAvailabilityTracker
import com.raddstream.app.player.DataSaver
import com.raddstream.app.player.DecoderMode
import com.raddstream.app.player.DeferredOffsetReporter
import com.raddstream.app.player.directVideoIsHls
import com.raddstream.app.player.directVideoMime
import com.raddstream.app.player.directVideoTitle
import com.raddstream.app.player.EpisodeOffsets
import com.raddstream.app.player.EpisodeProgression
import com.raddstream.app.player.ExternalSubtitle
import com.raddstream.app.player.HandoffWhy
import com.raddstream.app.player.KeepResult
import com.raddstream.app.player.KeepUiState
import com.raddstream.app.player.LadderForScope
import com.raddstream.app.player.LadderRung
import com.raddstream.app.player.LanguageDefaults
import com.raddstream.app.player.NextEpisodeAction
import com.raddstream.app.player.PlaybackBundle
import com.raddstream.app.player.PlaybackInfo
import com.raddstream.app.player.PlaybackMediaItemFactory
import com.raddstream.app.player.PlaybackRendition
import com.raddstream.app.player.PlayTarget
import com.raddstream.app.player.PlayerOrientation
import com.raddstream.app.player.PlayerSessionStore
import com.raddstream.app.player.recipe.RecipeReporter
import com.raddstream.app.player.recipe.RecipeRunner
import com.raddstream.app.player.PrintInfo
import com.raddstream.app.player.SessionInfo
import com.raddstream.app.player.ShareMoment
import com.raddstream.app.player.PlayerUiState
import com.raddstream.app.player.QualityLadder
import com.raddstream.app.player.RippleState
import com.raddstream.app.player.ScreenZone
import com.raddstream.app.player.SleepMode
import com.raddstream.app.player.SleepTick
import com.raddstream.app.player.SleepTimer
import com.raddstream.app.player.StartDeadline
import com.raddstream.app.player.StartPhase
import com.raddstream.app.player.SubtitleTrackDecision
import com.raddstream.app.player.SubtitleTrackPolicy
import com.raddstream.app.player.SubtitleUiSettings
import com.raddstream.app.player.TrackUiOption
import com.raddstream.app.player.TracksInfo
import com.raddstream.app.player.ViewMode
import com.raddstream.app.player.abRepeatWithA
import com.raddstream.app.player.abRepeatWithB
import com.raddstream.app.player.clampVideoPan
import com.raddstream.app.player.isStuckBuffering
import com.raddstream.app.player.loopTargetMs
import com.raddstream.app.player.mergePostPlayPreviews
import com.raddstream.app.player.manualVideoConstraint
import com.raddstream.app.player.maxVideoSizeForBand
import com.raddstream.app.player.resolveStartBand
import com.raddstream.app.player.resolveStartBandDetailed
import com.raddstream.app.player.shouldAutoAdvance
import com.raddstream.app.player.showInPlaybackNext
import com.raddstream.app.player.subtitle.OverlayCue
import com.raddstream.app.http.CookieSessionStore
import com.raddstream.app.http.applyPerItemHeaders
import com.raddstream.app.http.harvestFrom
import com.raddstream.app.player.subtitle.OverlaySubtitleFile
import com.raddstream.app.player.subtitle.SubtitleFormat
import com.raddstream.app.player.subtitle.SubtitleLineJump
import com.raddstream.app.player.subtitle.SubtitleParser
import com.raddstream.app.player.subtitles.AudioOffset
import com.raddstream.app.player.subtitles.SubtitleOffset
import com.raddstream.app.data.DeviceIdentity
import com.raddstream.app.data.LocalResumeRepository
import com.raddstream.app.data.isLocalResumeUri
import com.raddstream.app.data.ServerSettingsRepository
import com.raddstream.app.data.cache.ConnectivityProbe
import com.raddstream.app.data.cache.NetworkClass
import com.raddstream.app.data.downloads.SmartDownloadsRunner
import com.raddstream.app.data.local.SyncedProgressDao
import com.raddstream.app.data.local.TitleSyncPrefs
import com.raddstream.app.data.local.TitleSyncPrefsDao
import com.raddstream.app.data.local.WatchHistoryDao
import com.raddstream.app.diagnostics.DiagnosticsBus
import com.raddstream.app.diagnostics.DiagnosticsSeverity
import com.raddstream.app.network.ApiProvider
import com.raddstream.app.network.diagnosticsTimingInterceptor
import com.raddstream.app.network.models.Post
import com.raddstream.app.network.models.parseCastNames
import com.raddstream.app.network.streamRedirectUrl
import com.raddstream.app.network.withVipPass
import com.raddstream.app.repository.CacheRepository
import com.raddstream.app.repository.CatalogRepository
import com.raddstream.app.repository.FavoritesRepository
import com.raddstream.app.repository.KeepOutcome
import com.raddstream.app.sync.SyncAccountRepository
import com.raddstream.app.ui.navigation.DeepLinks
import dagger.hilt.android.lifecycle.HiltViewModel
import dagger.hilt.android.qualifiers.ApplicationContext
import javax.inject.Inject
import kotlin.math.sign
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import retrofit2.HttpException

/**
 * Dev-cleanup (Nov 2026, E1): the service-bind failure shows this one fixed sentence.
 * A literal, not a player_* resource — the ChromeCopy ratchet requires every player_*
 * string to be painted from PlayerScreen.kt, and this card is set here, in the ViewModel,
 * before the screen ever sees it. The ViewModel's other viewer copy is literals too.
 */
internal const val PLAYER_SERVICE_UNAVAILABLE_MESSAGE = "Couldn't open the player. Try again."

/**
 * UI brain of the player. It does NOT own an ExoPlayer — [com.raddstream.app.player.PlaybackService]
 * does. This ViewModel drives that player through a Media3 [MediaController] (the same object
 * that backs notifications / lock screen / headsets) and keeps every MX-style control surface
 * state in one immutable [PlayerUiState].
 *
 * Created with `hiltViewModel()` from `PlayerScreen`.
 */
@HiltViewModel
@OptIn(UnstableApi::class)
class PlayerViewModel @Inject constructor(
    @ApplicationContext private val appContext: Context,
    private val apiProvider: ApiProvider,
    private val settingsRepository: ServerSettingsRepository,
    private val catalogRepository: CatalogRepository,
    private val favoritesRepository: FavoritesRepository,
    private val syncAccountRepository: SyncAccountRepository,
    private val watchHistoryDao: WatchHistoryDao,
    // Defect C (8 Dec 2026): the Room side of "Start over" needs the
    // synced-progress row cleared too — see [resolveResume].
    private val syncedProgressDao: SyncedProgressDao,
    private val titleSyncPrefsDao: TitleSyncPrefsDao,
    private val localResumeRepository: LocalResumeRepository,
    private val connectivityProbe: ConnectivityProbe,
    private val smartDownloads: SmartDownloadsRunner,
    private val cacheRepository: CacheRepository,
) : ViewModel() {

    private val store: PlayerSessionStore = PlayerSessionStore.Instance

    /**
     * G7 — SEAM: the headers subtitle fetches send. Default: the active
     * rendition's PlaybackInfo.httpHeaders — the same source #1 uses, and
     * the ONLY source (see [SubtitleHeaderProvider]). #1 has merged, so
     * the default is live; a caller may still swap in a different
     * provider with one line:
     * `subtitleHeaderProvider = <the provider #1 built>`.
     * `internal` (not private) so a test can swap in a fake provider.
     */
    internal var subtitleHeaderProvider: SubtitleHeaderProvider =
        SubtitleHeaderProvider { store.activeRendition()?.playback?.httpHeaders.orEmpty() }

    /**
     * G7: one parsed overlay file per bundle subtitle URL, for the life of
     * this ViewModel — switching languages reuses the loaded file instead
     * of re-fetching, and never touches the MediaItem. Cleared when a new
     * bundle retires the old files (see [applyBundleCustomSubtitle]).
     */
    private val bundleSubtitleFiles = BundleSubtitleFiles { option ->
        val text = fetchSubtitleText(option.url) ?: return@BundleSubtitleFiles null
        runCatching {
            SubtitleParser.parseOverlay(text, SubtitleFormat.fromFileNameOrMime(option.formatHint))
        }.getOrNull()
    }

    // MX #9 — Cast: the server's chromecast switch and whether the Cast
    // framework can initialise on this device, as the ViewModel last saw
    // them. The button needs the switch plus an unlocked player plus a
    // working Cast framework; it does NOT need a receiver already
    // discovered — Home shows the same route-picker whenever Cast can
    // initialise, and the picker itself says "no devices" when there is
    // nothing to cast to (PL-20: gating on a discovered receiver hid the
    // button on every receiver-less network, including the device that
    // proved it). The store's gate needs the switch plus the lock only
    // (a session cannot exist without a device).
    private var castFeatureEnabled: Boolean = true
    private var castInitialised: Boolean = false
    private val castAvailabilityTracker = CastAvailabilityTracker(appContext)

    /**
     * MX #9 — recompute the Cast gate after any input moves: the server
     * switch, Cast initialising, or the lock changing.
     * The store's answer is what the service enforces (it ends a live
     * session the moment the lock lands); the UI's answer additionally
     * needs Cast to initialise at all.
     */
    private fun recomputeCastAllowed() {
        val allowed = castFeatureEnabled && !_ui.value.locked
        store.setCastAllowed(allowed)
        _ui.update { it.copy(castAvailable = castInitialised && allowed) }
    }

    private var controller: MediaController? = null
    private var tickerJob: Job? = null

    /**
     * Monotonic instant the current load's start clock armed
     * (`elapsedRealtime`, so a sleeping phone does not gift the deadline
     * free seconds). Salaar (2026-11-13): this is NOT stamped at Play press
     * — it arms in the ticker, on the first tick where the player is no
     * longer IDLE, i.e. the moment Media3 holds a URL and is loading an
     * address. The seconds between the tap and the load are not the load's:
     * a slow server resolve (measured 5.7–10.4 s cold) must not spend the
     * give-up budget before the player has anything to play. Null once a
     * first frame has rendered, so no stale attempt can fire.
     */
    private var startAttemptAtMs: Long? = null

    /**
     * Monotonic instant the current load was requested, for the one case
     * the start clock never arms: a load that never reaches Media3 at all.
     * The ticker backdates [startAttemptAtMs] to this instant once thirty
     * seconds have passed without the player leaving IDLE, so the give-up
     * still fires on the normal path instead of waiting forever.
     */
    private var loadRequestedAtMs: Long? = null

    /** True while the start clock is still waiting for Media3 to hold a URL. */
    private var startClockPending: Boolean = false

    /**
     * Link-report bookkeeping (Session 123): the handle a `played` report was
     * already sent for, and the attempt a `failed` report was already sent for.
     * One report per handle / per attempt — the ticker visits every 200 ms and
     * must never turn one playback into dozens of rows. Both reset naturally:
     * a new bundle carries a new handle, a new attempt a new timestamp.
     */
    private var playedReportHandle: String? = null
    private var failedReportAttemptAtMs: Long? = null

    /**
     * P12 (round 2): the monotonic instant the current mid-playback
     * rebuffer began (null when not stalled). The ticker stamps it on
     * the first stalled tick and clears it the moment buffering ends or
     * playback resumes — a stall that clears and returns is a new stall,
     * not the old one continuing.
     */
    private var bufferingSinceMs: Long? = null

    private var keepJob: Job? = null
    private var settingsJob: Job? = null
    private var bingeResolveJob: Job? = null
    private var bingePrefetchJob: Job? = null

    /**
     * The operator's `feature_flags.downloads`, on until the board says otherwise. It decides
     * whether this player offers a keep at all — see [refreshKeepState] and [keepCurrent].
     */
    private var downloadsAllowed: Boolean = true

    /**
     * The viewer's own player defaults (plan §5 step 10, P36): autoplay-next, on until
     * the viewer turns it off (plan D4), and the standing default quality band ("auto"
     * = no default). [defaultQualitySet] tells a picked "Auto" apart from a never
     * picked one: only the second starts playback at 480p. Collected, not sampled,
     * so a change in Settings reaches a player that is already running before the
     * next episode ends.
     */
    private var autoplayNext: Boolean = true
    private var defaultQualityBand: String = LadderForScope.AUTO
    private var defaultQualitySet: Boolean = false

    private val sleepTimer = SleepTimer()

    /**
     * The binge policy plus the fire-once set it makes its caller own. Lives here because
     * the ViewModel is the only place that knows both the progress tick and the session
     * lifecycle; the planner itself never touches the player.
     */
    private val bingePlanner = BingePrefetchPlanner()

    /** The next episode's handle, once looked up; null means "not addressable yet". */
    private var nextEpisodeHandle: String? = null

    /**
     * Everything needed to open the successor without touching the catalog again: its
     * handle, rungs and the scope it belongs to. [resolved] flips when the 85% pass has
     * asked our redirector about the handle, which is what makes the open instant.
     */
    private data class PreparedNextEpisode(
        val season: Int,
        val episode: Int,
        val handle: String,
        val title: String,
        val backupHandles: List<String>,
        val rungs: List<LadderRung>,
        val startBand: String?,
        val auto: Boolean,
        val resolved: Boolean = false,
        /** PL-12: the successor's still, year and cast — the end card's "Up next" preview. */
        val posterUrl: String? = null,
        val year: Int? = null,
        val castNames: List<String> = emptyList(),
    )

    private var preparedNextEpisode: PreparedNextEpisode? = null

    /**
     * PL-12: publish the prepared successor's title, number and still into the state —
     * the end card's "Up next" preview and the countdown card read it from here — or
     * clear all four when nothing is prepared. Called wherever `preparedNextEpisode`
     * is assigned or cleared, so the state can never name a successor that is gone.
     */
    private fun publishNextEpisode() {
        val prepared = preparedNextEpisode
        _ui.update {
            it.copy(
                nextEpisodeTitle = prepared?.title,
                nextEpisodeSeason = prepared?.season,
                nextEpisodeEpisode = prepared?.episode,
                nextEpisodePosterUrl = prepared?.posterUrl,
            )
        }
    }

    /**
     * The autoplay-next countdown (Session 123, PL-1): the job ticking the ten
     * seconds between an episode's end and the advance, and the action it will
     * fire when it reaches zero. Cancelling the job is cancelling the advance —
     * the viewer chose to stay — so every path that opens something else
     * (a manual Next, a new bundle) clears both without firing.
     */
    private var autoplayCountdownJob: Job? = null
    private var pendingAutoplayAction: NextEpisodeAction.NextBundleRequest? = null

    /** In-run resume memory; cross-launch persistence is a data-agent request (handoff). */
    private val resumeByTarget = HashMap<String, Long>()

    /**
     * The key the current bundle was opened under — the stream-id handle (or the local file
     * address for an on-device print). Every read of [resumeByTarget] uses it, and
     * [seedResumeFromStoredPositions] resolves the work scope through it (`peekWorkRef` maps
     * handle → scope), so positions measured during playback must be written under it too.
     * Sweep #10: `rememberResume` used to key by `target.workKey` instead, orphaning every
     * pause/destroy position under a key no reader consults while the stale handle-keyed
     * seed kept offering "Resume from X".
     */
    private var activeResumeKey: String? = null

    /**
     * Whether the bundle now playing is a staged live channel. Set in
     * [beginBundle] from the store's per-handle flag — the Live TV tap
     * staged it — and cleared for every other bundle, so a movie opened
     * after a channel in the same session is VOD again. The ticker ORs
     * it with Media3's `isCurrentMediaItemLive`, which reads false for a
     * channel whose HLS playlist carries an end tag (Discover Pakistan's
     * 2:00:12 DVR window). A quality switch re-begins the bundle with the
     * same handle, so the flag survives it.
     */
    private var stagedLiveChannel = false

    /**
     * Whether this device has a sync key, mirrored so a twice-a-second tick can read a boolean
     * instead of suspending on a Flow. False is the ordinary case, and then every account call
     * below returns before it builds a request — the player is exactly what it was before the
     * optional account existed.
     */
    private var syncSignedIn: Boolean = false

    /**
     * Whether the server has confirmed paid VIP for this account. Mirrored rather than
     * sampled for the same reason as [syncSignedIn]: a break decision is made on a tap, not
     * in a suspending context. It is the ledger's answer and nothing else — a rewarded
     * device pass is a separate fact and is read where it is stored.
     */
    private var syncEntitled: Boolean = false

    /**
     * The operator's 1080p/4K switch, mirrored from remote config. On is the shipped default,
     * the fail-closed mirror of the server gate (seeded and live ON): until remote config
     * says otherwise, a free viewer is never offered a rung the server will 402.
     * [premiumAccess] is what the gate is actually handed at every site below.
     */
    private var qualityGateEnabled: Boolean = true
    private var freeQualityCap: String = "720p"
    /** Data Saver — on by default, so mobile-data titles start at 480p. */
    private var dataSaver: Boolean = true
    /** MX idea #3: the decoder mode in force, mirrored from the store so a tap reads the live value, not a stale echo. */
    private var decoderMode: DecoderMode = DecoderMode.HARDWARE
    /** Wi-Fi-only downloads — on by default; the Keep button honours it (Session 123). */
    private var wifiOnlyDownloads: Boolean = true
    /** Delete a watched download to free the space — off by default (user decision 04:42 PKT 20 Nov; Session 123: series episodes too). */
    private var autoDeleteWatched: Boolean = false
    /**
     * MX #7 — Kids Lock: the mode in force, mirrored from DataStore.
     * [kidsUnlockGranted] is the PIN's grant for THIS title only — a new
     * episode re-locks, and turning the mode off clears it.
     */
    private var kidsMode: Boolean = false
    private var kidsUnlockGranted: Boolean = false

    /** A confirmed member, or everyone while the operator has not turned gating on. */
    private val premiumAccess: Boolean get() = VipQualityGate.premiumAccess(qualityGateEnabled, syncEntitled)

    private val _ui = MutableStateFlow(PlayerUiState())
    val uiState: StateFlow<PlayerUiState> = _ui.asStateFlow()

    private val _events = MutableSharedFlow<PlayerEvent>(extraBufferCapacity = 8)
    val events: SharedFlow<PlayerEvent> = _events.asSharedFlow()

    /** The service-side player, exposed read-only so `PlayerView` can attach to it. */
    private val _player = MutableStateFlow<Player?>(null)
    val player: StateFlow<Player?> = _player.asStateFlow()

    /** Externally parsed subtitle (custom-render path). Null → native rendering only. */
    private var customSubtitleFile: OverlaySubtitleFile? = null
    /** True when the loaded overlay file came from the bundle (Gap A3), not from the viewer. */
    private var customSubtitleFromBundle: Boolean = false

    init {
        connectController()
        observeStore()
        observeSettings()
        observeSyncAccount()
    }

    /**
     * The two account facts this player cares about, plus the one device fact: is there a key,
     * what does the ledger say about it, and is a rewarded pass still running. Collected rather
     * than sampled, so signing in or out mid-session is felt by a player that is already
     * running, and so the tick loop never has to suspend to ask.
     */
    private fun observeSyncAccount() {
        viewModelScope.launch {
            syncAccountRepository.signedIn.collect { signIn -> syncSignedIn = signIn }
        }
        viewModelScope.launch {
            syncAccountRepository.entitlement.collect { earned ->
                syncEntitled = earned?.vip == true
                // A membership approved mid-playback should make its rungs selectable now,
                // not after the next episode.
                armQualityChoices()
            }
        }
        viewModelScope.launch {
            settingsRepository.qualityGateEnabled.collect { enabled ->
                qualityGateEnabled = enabled
                armQualityChoices()
            }
        }
        viewModelScope.launch {
            settingsRepository.freeQualityCap.collect { cap ->
                freeQualityCap = cap
                armQualityChoices()
            }
        }
        viewModelScope.launch {
            settingsRepository.dataSaver.collect { enabled ->
                dataSaver = enabled
                _ui.update { it.copy(dataSaver = enabled) }
                armQualityChoices()
            }
        }
        viewModelScope.launch {
            settingsRepository.autoPip.collect { enabled ->
                _ui.update { it.copy(autoPip = enabled) }
            }
        }
        viewModelScope.launch {
            settingsRepository.wifiOnlyDownloads.collect { enabled ->
                wifiOnlyDownloads = enabled
            }
        }
        viewModelScope.launch {
            settingsRepository.autoDeleteWatched.collect { enabled ->
                autoDeleteWatched = enabled
            }
        }
    }

    /**
     * The preferences the policy classes read. Collected, not sampled, so the settings
     * screen changing a value is felt by a player that is already running.
     */
    private fun observeSettings() {
        settingsJob?.cancel()
        settingsJob = viewModelScope.launch {
            settingsRepository.audioBoostLevel.collect { level ->
                _ui.update { it.copy(audioBoostLevel = AudioBoostUi.offeredLevel(level)) }
                applyPlayerVolume()
            }
        }
        // MX idea #8: the persisted equalizer state lands in the UI state
        // and is pushed to the store, so a mix made in an earlier session
        // is the mix the next episode starts with.
        viewModelScope.launch {
            settingsRepository.eqState.collect { eq ->
                _ui.update { it.copy(eqState = eq) }
                pushAudioEnhancement(AudioBoostUi.splitGain(_ui.value.audioBoostLevel, _ui.value.userVolume).dspGain)
            }
        }
        viewModelScope.launch {
            combine(
                settingsRepository.userRegion,
                settingsRepository.preferredAudioLanguage,
                settingsRepository.preferredSubtitleLanguage,
            ) { region, audio, subtitle ->
                Triple(
                    LanguageDefaults.effectiveAudioLanguage(audio, region),
                    LanguageDefaults.effectiveAudioFallback(region),
                    LanguageDefaults.effectiveSubtitleLanguage(subtitle, region),
                )
            }.collect { (audio, fallback, subtitle) ->
                // PL-15: the settings flow has caught up with the viewer's
                // own pick — the stored value now IS the pick, so the
                // in-memory guard can retire. Until then the guard is what
                // keeps the stale stored value from re-applying over it.
                if (manualAudioLanguage != null && audio == manualAudioLanguage) manualAudioLanguage = null
                _ui.update {
                    it.copy(
                        preferredAudioLanguage = audio,
                        preferredAudioFallback = fallback,
                        preferredSubtitleLanguage = subtitle,
                    )
                }
                applyPreferredAudioTrack()
                applyPreferredSubtitleTrack()
            }
        }
        // …plus the one display preference the player owns: Ghost mode or the full chrome.
        viewModelScope.launch {
            settingsRepository.viewModeChoice.collect { name ->
                _ui.update { it.copy(viewMode = ViewMode.fromName(name)) }
            }
        }
        // MX idea #3: the persisted decoder mode — the store is the
        // in-process truth the service builds its player from, so the
        // stored choice lands there (the service rebuilds if it already
        // built the other mode, before the first play).
        viewModelScope.launch {
            settingsRepository.decoderMode.collect { name ->
                store.setDecoderMode(DecoderMode.fromName(name))
            }
        }
        // The stored subtitle look. Nothing is written back: the sync offset belongs to this
        // viewing, so the live value rides through `withDelay` and a store answer — including
        // the echo of the viewer's own write — can never reset a delay they dialled in.
        viewModelScope.launch {
            settingsRepository.subtitleStyle.collect { style ->
                _ui.update { it.copy(subtitle = style.withDelay(it.subtitle.delayMs)) }
            }
        }
        // …and the operator's answer for that same preference. Nothing is written back: the
        // viewer's stored choice survives, and PlayerUiState.pureCinema is the one place that
        // refuses to honour it while `pure_cinema` is off, so the frame returns on its own.
        viewModelScope.launch {
            settingsRepository.pureCinemaFeatureEnabled.collect { allowed ->
                _ui.update { it.copy(pureCinemaAllowed = allowed) }
            }
        }
        // MX #9 — Cast: the server's chromecast switch, the Cast
        // framework initialising on this device, and the session state
        // the service publishes. Collected, not sampled, so Cast
        // initialising mid-play offers the button, and a switch flipped
        // off takes it away without a relaunch. A receiver appearing or
        // vanishing does NOT move the button (PL-20): the picker owns
        // that answer, and the button must be there to open it.
        viewModelScope.launch {
            settingsRepository.castFeatureEnabled.collect { enabled ->
                castFeatureEnabled = enabled
                recomputeCastAllowed()
            }
        }
        viewModelScope.launch {
            castAvailabilityTracker.initialised.collect { ready ->
                castInitialised = ready
                recomputeCastAllowed()
            }
        }
        viewModelScope.launch {
            store.castIsCasting.collect { casting ->
                _ui.update { it.copy(isCasting = casting) }
            }
        }
        viewModelScope.launch {
            store.castDeviceName.collect { name ->
                _ui.update { it.copy(castDeviceName = name) }
            }
        }
        // The board's downloads switch, which decides whether the keep chip is offered at all.
        // Re-asking the keep state is what makes a refresh take the chip away mid-play instead
        // of leaving a button that can no longer write a file.
        viewModelScope.launch {
            settingsRepository.downloadsFeatureEnabled.collect { allowed ->
                downloadsAllowed = allowed
                refreshKeepState()
            }
        }
        // The viewer's own player defaults (plan §5 step 10): the autoplay-next switch
        // gates the auto-advance, and the default band is the rung a new title starts
        // on when Play was Auto. Collected, not sampled, so a change in Settings reaches
        // a player that is already running.
        viewModelScope.launch {
            settingsRepository.autoplayNext.collect { enabled -> autoplayNext = enabled }
        }
        viewModelScope.launch {
            settingsRepository.defaultQuality.collect { band -> defaultQualityBand = band }
        }
        viewModelScope.launch {
            settingsRepository.defaultQualitySet.collect { set -> defaultQualitySet = set }
        }
        // MX #7 — Kids Lock: the mode, collected not sampled, so a parent
        // turning it on reaches a player that is already running — the next
        // episode locks, and the state flag tells the screen the unlock
        // needs the PIN. Turning it off clears the grant with the mode.
        // Turning it on also locks a bundle already playing: the DataStore
        // read can land after the first bundle, and a player opened in
        // kids mode must never start unlocked on that race.
        viewModelScope.launch {
            settingsRepository.kidsModeActive.collect { active ->
                kidsMode = active
                if (!active) kidsUnlockGranted = false
                _ui.update { it.copy(kidsMode = active) }
                if (active && store.bundle.value != null) {
                    kidsUnlockGranted = false
                    _ui.update { it.copy(locked = true) }
                    recomputeCastAllowed()
                }
            }
        }
    }

    // ── Service connection ───────────────────────────────────────────────────────

    private fun connectController() {
        val token = SessionToken(appContext, ComponentName(appContext, com.raddstream.app.player.PlaybackService::class.java))
        // MediaController.Builder in 1.3.1 has only buildAsync() (verified in source).
        val future = MediaController.Builder(appContext, token).buildAsync()
        future.addListener({
            try {
                val c = future.get()
                controller = c
                _player.value = c
                // The service is a process singleton and may still hold a previous screen's
                // sync; a fresh ViewModel starts at 0, so publish that before playback starts.
                store.subtitleOffsetMs = _ui.value.subtitle.delayMs
                c.addListener(playerListener)
                // Video-audit #23: ground the buffering derivation from the
                // controller's own halves — a listener added mid-stall must
                // not read the IDLE/true defaults as a fact.
                lastPlaybackState = c.playbackState
                lastPlayWhenReady = c.playWhenReady
                updateBufferingFlag()
                // P-1: the service is a process singleton and never resets
                // speed, so a fresh ViewModel can inherit a previous
                // screen's 2x from the service player. A new player session
                // always starts at 1.0 (the ui default too) — the speed
                // sheet never shows a speed the player is not using.
                if (c.playbackParameters.speed != 1f) c.playbackParameters = PlaybackParameters(1f)
                _ui.update { it.copy(connected = true) }
                startTicker()
            } catch (t: Throwable) {
                // Dev-cleanup (Nov 2026, E1): the card shows one fixed sentence — the
                // exception's own words are logcat-only, never viewer copy.
                Log.e("PlayerViewModel", "MediaController bind failed", t)
                _ui.update {
                    it.copy(
                        connectionError = PLAYER_SERVICE_UNAVAILABLE_MESSAGE,
                        // PL-3: a bind failure with no network is the offline card, not the
                        // generic service error — the viewer can act on the first, not the second.
                        isOffline = connectivityProbe.current() == NetworkClass.NONE,
                    )
                }
            }
        }, ContextCompat.getMainExecutor(appContext))
    }

    // Video-audit #23 (27 Nov 2026): the raw halves behind isBuffering.
    // A pause fires only onPlayWhenReadyChanged and a stall only
    // onPlaybackStateChanged, so neither callback alone can derive the
    // flag — both keep their half here and [updateBufferingFlag] derives
    // it. Grounded from the controller at bind time (see connectController)
    // so the first state callback never reads a stale default.
    private var lastPlaybackState: Int = Player.STATE_IDLE
    private var lastPlayWhenReady: Boolean = true

    /**
     * Video-audit #23: buffering is "trying to play but stalled". A paused
     * player is not trying — its BUFFERING state is a leftover from the
     * stall it was paused in, not a wait the viewer is in. Clearing the
     * flag on pause stands down the centre spinner, the buffering plate
     * and the stuck card together, and the status word falls through to
     * PAUSED, so no two indicators ever contradict each other again.
     */
    private fun updateBufferingFlag() {
        val buffering = lastPlaybackState == Player.STATE_BUFFERING && lastPlayWhenReady
        _ui.update { if (it.isBuffering == buffering) it else it.copy(isBuffering = buffering) }
    }

    private val playerListener = object : Player.Listener {
        override fun onIsPlayingChanged(isPlaying: Boolean) {
            // PL-3: a first frame playing is the proof the network is back — the
            // offline card clears itself, no retry tap needed.
            _ui.update { it.copy(isPlaying = isPlaying, isOffline = if (isPlaying) false else it.isOffline) }
        }

        override fun onVideoSizeChanged(videoSize: VideoSize) {
            // PL-10: the video's own aspect ratio, for the PiP params. A zero height
            // is a size that says nothing — keep the previous ratio, never a NaN.
            if (videoSize.height > 0) {
                _ui.update { it.copy(videoAspectRatio = videoSize.width.toFloat() / videoSize.height.toFloat()) }
            }
        }

        override fun onPlaybackStateChanged(playbackState: Int) {
            // Video-audit #23 (27 Nov 2026): isBuffering means "trying to
            // play but stalled", not "the pipeline is loading while
            // paused". ExoPlayer keeps playbackState BUFFERING after a
            // pause mid-stall, so the old one-line derivation showed the
            // "Buffering…" chip over a PAUSED picture (frame 1:02: frame
            // + PAUSED + Buffering at once). The raw halves are kept and
            // the flag is derived from both; [updateBufferingFlag] is the
            // one writer, called from here and from onPlayWhenReadyChanged,
            // because a stall fires only the first and a pause only the
            // second.
            lastPlaybackState = playbackState
            _ui.update {
                it.copy(
                    isEnded = playbackState == Player.STATE_ENDED,
                    // The ended successor offer dies the moment playback leaves the ended
                    // state — a replay or a new title must not inherit the last episode's
                    // Next Episode button.
                    endedHasNextEpisode = if (playbackState == Player.STATE_ENDED) it.endedHasNextEpisode else false,
                )
            }
            updateBufferingFlag()
            // PL-14: a frame landed — the start succeeded, so the next
            // rate-limit refusal earns its own automatic retry. Gated on
            // no give-up showing, so a READY during the 5 s wait cannot
            // re-arm the flag and loop the retry.
            if (playbackState == Player.STATE_READY && _ui.value.giveUp == null) {
                rateLimitAutoRetryUsed = false
            }
            if (playbackState == Player.STATE_ENDED) {
                rememberResume()
                handleSleepEndOfVideo()
                maybeAutoDeleteWatchedEpisode()
                onEpisodeEndedSmartDownloads()
                loadPostPlayPreviews()
            }
        }

        override fun onPlayWhenReadyChanged(playWhenReady: Boolean, reason: Int) {
            // Video-audit #23: the other half of the derivation — pausing
            // mid-stall clears the buffering flag at once (no waiting for a
            // state change that never comes), resuming re-arms it when the
            // pipeline is still stalled.
            lastPlayWhenReady = playWhenReady
            updateBufferingFlag()
        }

        override fun onTracksChanged(tracks: Tracks) {
            val audio = TrackMapper.options(tracks, C.TRACK_TYPE_AUDIO)
            // A1: the variant actually playing — the rung names the source,
            // the selected video Format names the variant inside its master.
            val videoFormat = TrackMapper.selectedVideoFormat(tracks)
            _ui.update { state ->
                // PL-15: one source for the checkmark. Media3's own
                // selection is adopted only when the VM has none yet, or
                // its id no longer exists (new file) — never over a live
                // pick, whose override Media3 has not reported back yet.
                // The sheet reads selectedAudioId alone, so the VM intent
                // and the Media3 report can no longer check two rows.
                val adoptedAudioId = when {
                    state.selectedAudioId == null -> audio.firstOrNull { it.selected }?.id
                    audio.none { it.id == state.selectedAudioId } -> audio.firstOrNull { it.selected }?.id
                    else -> state.selectedAudioId
                }
                state.copy(
                    audioTracks = audio,
                    subtitleTracks = TrackMapper.options(tracks, C.TRACK_TYPE_TEXT),
                    selectedAudioId = adoptedAudioId,
                    frameRate = TrackMapper.selectedVideoFrameRate(tracks) ?: state.frameRate,
                    // A1: keep the last known variant when this report
                    // names none, same as frameRate above — a report with
                    // no selected video track must not blank the sheet.
                    playingVideoHeight = videoFormat?.height?.takeIf { it > 0 } ?: state.playingVideoHeight,
                    playingVideoBitrate = videoFormat?.bitrate?.takeIf { it > 0 } ?: state.playingVideoBitrate,
                )
            }
            // A1: same re-application path as the audio preference — a
            // failover hop rebuilds the item, and a player rebuild resets
            // the parameters, so the pin is re-asserted on every report.
            applyManualVideoConstraint()
            // Tracks only become decidable now: the media item is prepared, so the audio
            // language the user set in Settings can be applied to the list the player just
            // reported. Also the first chance a fresh playback gets — a preference set before
            // the stream existed could not be honoured anywhere else. The subtitle row applies
            // at the same moment, for the same reason, through its own fire-once gate.
            applyPreferredAudioTrack()
            applyPreferredSubtitleTrack()
            applyBundleCustomSubtitle()
        }

        override fun onPlaybackParametersChanged(playbackParameters: PlaybackParameters) {
            _ui.update {
                it.copy(
                    speed = playbackParameters.speed,
                    // While boosting, the boost value is "the" speed; keep the flag honest.
                    boosting = it.boosting && playbackParameters.speed != it.speed,
                )
            }
        }
    }

    private fun observeStore() {
        viewModelScope.launch {
            store.bundle.collect { b ->
                // A new bundle is a new episode: any countdown belonging to the
                // ended one is dropped, never carried across.
                clearAutoplayCountdown()
                _ui.update { it.copy(bundle = b, activeRendition = store.activeRendition(), endedHasNextEpisode = false, activeSkipSegment = null, postPlayPreviews = emptyList()) }
                // REA #3: a new bundle is a new title — its saved sync
                // offsets land here, before the first frame the viewer
                // judges. A rung switch is the same bundle, so the guard
                // inside applySavedSyncPrefs keeps it from re-reading.
                applySavedSyncPrefs(b?.target?.workKey?.takeIf { it.isNotBlank() })
                // A1: a new bundle is a new title — a manual pin from the
                // last one must not leak into it. armQualityChoices below
                // re-derives the pin from this title's own plan (or leaves
                // it clear when the plan is Auto / unstaged).
                manualVideoBand = null
                armQualityChoices()
                // A rung Auto moved to is the SAME episode in a different address, so the
                // binge policy must not be re-armed by it; only a new file or a new episode
                // is a new lifecycle. The cache session does change with the address.
                refreshKeepState()
                val key = bingeBundleKey(b)
                if (key != watchedBingeKey) {
                    watchedBingeKey = key
                    bingePlanner.reset()
                    nextEpisodeHandle = null
                    preparedNextEpisode = null
                    publishNextEpisode()
                    bingeResolveJob?.cancel()
                    bingePrefetchJob?.cancel()
                    if (b != null) prepareBingePrefetch(b)
                    // MX #7 — Kids Lock: a new episode starts locked — the
                    // kid watches, the controls stay put until a parent
                    // unlocks them with the PIN. A rung switch is not a new
                    // episode (same key), so it never re-locks mid-play.
                    if (b != null && kidsMode) {
                        kidsUnlockGranted = false
                        _ui.update { it.copy(locked = true) }
                        recomputeCastAllowed()
                    }
                }
            }
        }
        viewModelScope.launch {
            store.activeRenditionIndex.collect {
                _ui.update { it.copy(activeRendition = store.activeRendition()) }
                armQualityChoices()
                refreshKeepState()
            }
        }
        viewModelScope.launch {
            store.autoBand.collect { band -> _ui.update { it.copy(autoQualityBand = band) } }
        }
        viewModelScope.launch {
            // MX idea #3: the store is the in-process truth for the decoder
            // mode — a tap, a persisted load, or a failover all land here —
            // so the chip reads it, never a second copy.
            store.decoderMode.collect { mode ->
                decoderMode = mode
                _ui.update { it.copy(decoderMode = mode) }
            }
        }
        // APP-13: each NEW failover record joins the diagnostics timeline
        // as a WARNING (label + reason + action). The log clears on a new
        // bundle, so a shrink resets the watermark instead of replaying
        // the whole log as new.
        var seenFailoverCount = 0
        viewModelScope.launch {
            store.failoverLog.collect { log ->
                if (log.size < seenFailoverCount) seenFailoverCount = 0
                val fresh = log.drop(seenFailoverCount)
                seenFailoverCount = log.size
                for (record in fresh) {
                    DiagnosticsBus.recordPlayback(
                        severity = DiagnosticsSeverity.WARNING,
                        summary = "Failover: ${record.label}",
                        detail = "${record.reason} — ${record.action}",
                        error = record.reason,
                    )
                }
                _ui.update { it.copy(failoverLog = log) }
            }
        }
        viewModelScope.launch {
            store.settledBanner.collect { banner -> _ui.update { it.copy(settledBanner = banner) } }
        }
        viewModelScope.launch {
            store.giveUp.collect { pair ->
                _ui.update { it.copy(giveUp = pair) }
                // PL-14 (7 Dec 2026): a rate-limit refusal on first tap
                // must not end in a dead end. One automatic retry, 5 s
                // later, per failed start — the card stays up with its
                // manual Retry meanwhile, and a manual Retry, a dismiss,
                // or a new load cancels the pending one (see
                // [retryCurrentCandidates] and [dismissGiveUp]). The flag
                // re-arms only when a frame lands (STATE_READY, below),
                // so a retry that fails again cannot loop.
                if (pair?.second == HandoffWhy.RATE_LIMITED) {
                    if (!rateLimitAutoRetryUsed) {
                        rateLimitAutoRetryUsed = true
                        rateLimitRetryJob?.cancel()
                        rateLimitRetryJob = viewModelScope.launch {
                            delay(RATE_LIMIT_AUTO_RETRY_MS)
                            retryCurrentCandidates()
                        }
                    }
                } else {
                    rateLimitRetryJob?.cancel()
                    rateLimitRetryJob = null
                }
            }
        }
        viewModelScope.launch {
            store.nextEpisode.collect { action ->
                if (action != null) handleCrossEpisodeAction(action)
            }
        }
        // Hybrid recipe engine (10 Dec 2026): the service asks for a
        // mid-play re-mint when a recipe-minted URL expires. The service
        // holds no API client, so the re-mint runs here — the same recipe
        // re-runs, the fresh URL swaps into the rendition in place, and
        // the load re-fires at the saved position. A failed re-mint hands
        // off honestly instead of looping on a dead address.
        viewModelScope.launch {
            store.recipeRemintRequests.collect { request -> handleRecipeRemint(request) }
        }
    }

    private var watchedBingeKey: String? = null

    /** The last A-B loop-back, on the monotonic clock: the re-arm guard in the policy. */
    private var lastAbLoopAtMs: Long? = null

    /** Which file the staged A-B segment belongs to (target + title); a new file clears it. */
    private var abRepeatScopeKey: String? = null

    /**
     * PL-16 (7 Dec 2026): the last position the ticker actually saw the
     * playhead at (> 0 only — a stalled load's 0s never overwrite it).
     * [switchPositionMs] falls back to it when the controller, the
     * remembered resume point and the state all read 0, so a quality
     * switch mid-scene keeps the position instead of restarting at
     * 0:00. Reset only when the bundle scope changes (see [beginBundle]);
     * a quality switch keeps the scope, so it keeps the position.
     */
    private var lastPlayingPositionMs: Long = 0L

    /**
     * PL-14 (7 Dec 2026): a rate-limit refusal gets one automatic retry
     * per failed start — the first tap must never end in a dead end. The
     * flag arms the retry and the job is the pending 5 s wait; both are
     * cancelled by a manual Retry, a dismiss, or a new load, and the flag
     * re-arms only when a frame lands (STATE_READY), so a retry that
     * fails again cannot loop.
     */
    private var rateLimitAutoRetryUsed: Boolean = false
    private var rateLimitRetryJob: Job? = null

    /**
     * PL-2 (7 Dec 2026): the sheets pause playback while open and resume
     * on close — but only when the sheet caused the pause. A manual
     * pause/play while a sheet is open takes over, so the close must not
     * resume over the viewer's own choice.
     */
    private var sheetPausedPlayback: Boolean = false

    private fun startTicker() {
        tickerJob?.cancel()
        var lastSleepTick = System.currentTimeMillis()
        tickerJob = viewModelScope.launch {
            while (true) {
                val c = controller
                if (c != null && c.isConnected) {
                    val now = System.currentTimeMillis()
                    val wasStarting = _ui.value.startPhase != StartPhase.NONE
                    // The live flag is the staged channel flag OR Media3's
                    // own read: a channel whose playlist carries an end tag
                    // reports false to Media3 and a DVR window as its
                    // duration (Discover Pakistan: 2:00:12). Live never
                    // adopts that window as a duration — the UI gates the
                    // seek bar and the time row on isLive, and a stale VOD
                    // duration must not ride along if the flag flips.
                    val live = stagedLiveChannel || c.isCurrentMediaItemLive
                    // PL-13 (7 Dec 2026): Media3's own seekability rides
                    // the same tick. A tail-cued MKV reports unseekable
                    // (FLAG_DISABLE_SEEK_FOR_CUES, PlayerExtractors) and
                    // every seekTo on it is a silent no-op — so the seek
                    // surfaces must dim instead of offering dead controls.
                    // PL-16 (same day): the last played position is kept
                    // here, never overwritten by the 0s a stalled load
                    // reports — switchPositionMs falls back to it when the
                    // controller, the resume point and the state all read 0.
                    val position = c.currentPosition
                    if (position > 0) lastPlayingPositionMs = position
                    // 7 Dec 2026 (build 2817): latch seekability (see
                    // seekableLatch) — once this item has reported seekable,
                    // a seek issued while it buffers still goes through.
                    if (c.isCurrentMediaItemSeekable) seekableLatch = true
                    _ui.update {
                        val duration = if (live) it.durationMs
                            else if (c.duration > 0) c.duration else it.durationMs
                        // MX #4: the Skip button follows the playhead — the
                        // segment whose window holds this position (see the
                        // copy below).
                        val skipCandidate = activeSegment(
                            it.bundle?.segments.orEmpty(), position,
                        )?.takeIf { skipTargetMs(it, duration) != null }
                        it.copy(
                            positionMs = position,
                            bufferedMs = bufferedOf(c),
                            durationMs = duration,
                            // F29 (Batch B): the live flag rides the same tick
                            // as the position — a live window stays live for
                            // the whole stream, and a VOD never flips to it.
                            isLive = live,
                            mediaSeekable = c.isCurrentMediaItemSeekable,
                            // P-3: the notice card's elapsed line counts from
                            // the request (Play press), so the resolve wait is
                            // counted too — published on every tick, whatever
                            // the start clock (which arms only once Media3
                            // holds a URL) says. Zero until a load is
                            // requested, and zero again after a first frame.
                            startRequestElapsedMs = loadRequestedAtMs?.let { requestedAt ->
                                (SystemClock.elapsedRealtime() - requestedAt).coerceAtLeast(0)
                            } ?: 0,
                            // MX #4: the Skip button follows the playhead —
                            // the segment whose window holds this position,
                            // and only when a jump target is known (an
                            // open-ended window in a file of unknown
                            // duration has nowhere to jump to, so the
                            // button stays hidden instead of seeking
                            // nowhere). The ticker visits every 200 ms,
                            // and every window is seconds long, so no
                            // window is ever missed between ticks.
                            // PL-3 (player polish): a dismissed Skip pill stays
                            // dismissed while its window is still the active
                            // one; a new window (or none) clears the
                            // dismissal, so the next episode's intro still
                            // offers its skip. Same rule for the Next-episode
                            // pill: the dismissal clears when the last-30s
                            // window closes, so seeking back into it offers
                            // the pill again.
                            activeSkipSegment =
                                if (skipCandidate == it.dismissedSkipSegment) null else skipCandidate,
                            dismissedSkipSegment =
                                if (skipCandidate != it.dismissedSkipSegment) null else it.dismissedSkipSegment,
                            nextEpisodePillDismissed =
                                if (!showInPlaybackNext(position, duration, it.nextEpisodeTitle != null, it.isEnded, it.locked)) {
                                    false
                                } else {
                                    it.nextEpisodePillDismissed
                                },
                        )
                    }
                    // A-B repeat (§5 P14): the ticker already visits every 200 ms, so
                    // it is the clock — when the playhead reaches B, seek back to A.
                    // The re-arm window inside the policy keeps a seek still in flight
                    // from being re-issued on every visit.
                    val loopTo = loopTargetMs(
                        _ui.value.positionMs, _ui.value.abRepeat, lastAbLoopAtMs,
                        SystemClock.elapsedRealtime(),
                    )
                    if (loopTo != null) {
                        lastAbLoopAtMs = SystemClock.elapsedRealtime()
                        seekTo(loopTo)
                    }
                    // The start deadline (§5 P5): the ticker already visits every 200 ms, so
                    // it is the clock — no second thread. A first frame disarms the attempt
                    // and records how long the start took, but only when the player really
                    // was starting: a quality switch mid-scene must not overwrite the
                    // route-open measurement with a near-zero one. The frame test is
                    // READY only, never a known duration: a stalled copy can know its
                    // duration from the playlist or file header while the picture is
                    // still black, and the old `isPlaying || duration > 0` test disarmed
                    // the deadline on that alone — the Pushpa 2 retest buffered forever
                    // with no error and no give-up card.
                    // Salaar (2026-11-13): the start clock arms here, when
                    // Media3 has a URL — not at Play press. The first
                    // connected tick where the player is no longer IDLE is
                    // the first moment it is loading an address; before
                    // that the service is still starting and the redirector
                    // has not been handed a media item, so the seconds
                    // between the tap and the load are not the load's. A
                    // slow server resolve (measured 5.7–10.4 s cold,
                    // ceiling ~20 s) must not spend the give-up budget
                    // before the player has anything to play. If the load
                    // never reaches Media3 at all, the clock backdates to
                    // the request once thirty seconds have passed, so the
                    // give-up still fires on the normal path instead of
                    // waiting forever.
                    if (startClockPending) {
                        if (c.playbackState != Player.STATE_IDLE) {
                            startAttemptAtMs = SystemClock.elapsedRealtime()
                            startClockPending = false
                        } else {
                            // A mutable property cannot be smart-cast, so
                            // the request instant is read once, locally.
                            val requestedAt = loadRequestedAtMs
                            if (requestedAt != null &&
                                SystemClock.elapsedRealtime() - requestedAt >=
                                StartDeadline.GIVE_UP_AFTER_MS
                            ) {
                                startAttemptAtMs = requestedAt
                                startClockPending = false
                            }
                        }
                    }
                    val attemptAt = startAttemptAtMs
                    if (attemptAt != null) {
                        val elapsed = SystemClock.elapsedRealtime() - attemptAt
                        val firstFrame = StartDeadline.hasFirstFrame(c.playbackState)
                        if (firstFrame) {
                            startAttemptAtMs = null
                            // P-3: the request instant is spent — a stale one
                            // would keep the notice's elapsed line growing
                            // after playback starts, and the backdate fallback
                            // only reads it while the clock is still pending.
                            loadRequestedAtMs = null
                            _ui.update {
                                it.copy(
                                    startElapsedMs = 0,
                                    startRequestElapsedMs = 0,
                                    lastFirstFrameMs = if (wasStarting) elapsed else it.lastFirstFrameMs,
                                    deadlineGiveUp = false,
                                )
                            }
                            // The link played: one `played` report per handle (Session
                            // 123). The first frame is the proof — a stalled copy can
                            // know its duration from the header while the picture is
                            // still black, so duration alone never counts. Best-effort
                            // and silent; a failed report is dropped, never shown.
                            reportLinkPlayedOnce(elapsed)
                        } else {
                            _ui.update {
                                it.copy(
                                    startElapsedMs = elapsed,
                                    deadlineGiveUp = elapsed >= StartDeadline.GIVE_UP_AFTER_MS,
                                )
                            }
                            // The link never produced a first frame before the
                            // deadline: one `failed` report per attempt (Session 123).
                            // This is the dead-link signal the server's link-health
                            // axis is built on — the give-up card the viewer sees is
                            // the same event, reported once, at the same moment.
                            if (elapsed >= StartDeadline.GIVE_UP_AFTER_MS &&
                                failedReportAttemptAtMs != attemptAt
                            ) {
                                failedReportAttemptAtMs = attemptAt
                                reportLinkFailedOnce(elapsed)
                            }
                        }
                    }
                    // H4 R7: a rendition abandoned mid-playback (after the first frame). The
                    // service recorded it in the store slot when the failover machine hopped
                    // or handed off; consume it once here and report it — best-effort and
                    // silent, like every other link report — so the server banks the dead
                    // winner and the next press does not re-serve it. This sits outside the
                    // start-attempt block above on purpose: after the first frame lands,
                    // `startAttemptAtMs` is null and that block never runs again.
                    store.midPlaybackFailure.value?.let { failure ->
                        store.clearMidPlaybackFailure()
                        viewModelScope.launch {
                            catalogRepository.reportLink(
                                handle = failure.handle,
                                event = "failed",
                                error = failure.summary,
                                failureClass = failure.failureClass,
                            )
                        }
                    }
                    // Sleep timer advance + fade (player volume = user volume × fade factor)
                    if (_ui.value.sleep.mode == SleepMode.COUNTDOWN) {
                        val tick = sleepTimer.onTick(now - lastSleepTick)
                        applySleep(tick)
                    }
                    tickBingePreload(_ui.value.positionMs, _ui.value.durationMs)
                    // The playhead is NOT reported from here. This ticker only runs while the player
                    // screen is composed, so pumping the cache from it stops the moment the viewer
                    // backgrounds the app — and at this clock it would ask the engine for a task
                    // lookup five times a second. PlaybackService owns the feed: it lives as long as
                    // the audio does, and it ticks the cache on the cache's own cadence.
                    // The account's own heartbeat: one report per fifteen seconds at most, and
                    // the gate is a boolean read, so this tick costs nothing when it is not due.
                    if (c.isPlaying) {
                        reportResume(c, c.currentPosition, forced = false)
                        // A local file has no sync scope, so reportResume
                        // returns early for it — but the durable local store
                        // still has to track playback, or a force-stop
                        // mid-playback leaves the last pause's value standing
                        // (2829 Test 4: paused at 2:00, offered 4:30).
                        rememberLocalPosition(c, c.currentPosition, forced = false)
                    }
                    lastSleepTick = now
                    // P12 (round 2): the stuck-rebuffer clock. The ticker
                    // already visits every 200 ms, so it is the clock — no
                    // second thread. A stall is buffering with no playback
                    // outside the start phase (the start path has its own
                    // deadline card); past 5 s the state flips and the
                    // stuck card replaces the bare plate. The clock stamps
                    // on the first stalled tick and clears the moment the
                    // stall ends, so a stall that clears and returns is a
                    // new stall.
                    val s = _ui.value
                    val stalled = s.isBuffering && !s.isPlaying && s.startPhase == StartPhase.NONE
                    if (stalled) {
                        val since = bufferingSinceMs ?: SystemClock.elapsedRealtime().also { bufferingSinceMs = it }
                        // Video-audit #6 (27 Nov 2026): a live stall gets
                        // the longer clock — a live start legitimately
                        // buffers 6–12 s while the resolve mints, so the
                        // 5 s VOD clock cried "slow connection" on a start
                        // that was succeeding.
                        if (!s.stuckBuffering && isStuckBuffering(SystemClock.elapsedRealtime() - since, s.isLive)) {
                            _ui.update { it.copy(stuckBuffering = true) }
                        }
                    } else if (s.stuckBuffering || bufferingSinceMs != null) {
                        bufferingSinceMs = null
                        _ui.update { it.copy(stuckBuffering = false) }
                    }
                }
                delay(200)
            }
        }
    }

    private fun bufferedOf(c: MediaController): Long =
        if (c.bufferedPosition > 0) c.bufferedPosition else c.currentPosition

    // ── Link reports (Session 123) ────────────────────────────────────────────

    /**
     * The handle this playback is streaming through, or null for local files.
     * A local file's rendition carries the literal streamId "local"
     * ([startLocalUri]) — that is not a server handle, so it never reaches
     * the link-report endpoint (3 Dec 2026, inventory 1-21: reporting it
     * answered 400).
     */
    private fun currentReportHandle(): String? =
        store.activeRendition()?.playback?.streamId
            ?.takeIf { it.isNotBlank() && it != "local" }

    /**
     * One `played` report per handle: the first frame is the proof the link
     * works. Runs in the background and never touches the UI — a failed report
     * is dropped by the repository, never shown and never retried.
     */
    private fun reportLinkPlayedOnce(firstFrameMs: Long) {
        val handle = currentReportHandle() ?: return
        if (playedReportHandle == handle) return
        playedReportHandle = handle
        viewModelScope.launch {
            catalogRepository.reportLink(
                handle = handle,
                event = "played",
                latencyMs = firstFrameMs.toInt().coerceAtLeast(0),
            )
        }
    }

    /**
     * One `failed` report per attempt: the give-up deadline passed with no
     * first frame. Same best-effort rule as [reportLinkPlayedOnce].
     */
    private fun reportLinkFailedOnce(elapsedMs: Long) {
        val handle = currentReportHandle() ?: return
        // Session 155 (S2): the give-up report carries the exact Media3
        // start error when the service recorded one, so the server names
        // why the file never produced a frame. Without it the report only
        // says the start timed out, which is the symptom, not the cause.
        val startError = store.lastStartError.value?.takeIf { it.isNotBlank() }
        viewModelScope.launch {
            catalogRepository.reportLink(
                handle = handle,
                event = "failed",
                latencyMs = elapsedMs.toInt().coerceAtLeast(0),
                error = startError ?: "Playback did not start",
            )
        }
    }

    // ── Play entry points ────────────────────────────────────────────────────────

    /**
     * Route path `player/{streamId}/{title}`: one opaque handle of ours. The address the
     * player loads is our own redirector for that handle, built here — never a URL that
     * came from a scraper, and never one that names where the file lives.
     */
    fun startStreamHandle(streamId: String, title: String, startOverrideMs: Long? = null, isQualitySwitch: Boolean = false) {
        viewModelScope.launch {
            // Session 126 (audit bug d): re-seed BEFORE the early-return guard — the
            // position may have moved on another device since this handle was opened,
            // and the old code returned without ever asking. The seed only writes
            // when the fresh row is strictly later (see ResumeSeed.newerSeed).
            // A hung resume lookup must never hold back Play: the seed is a
            // nicety, and five seconds without an answer means playing from
            // the start instead of waiting on a row.
            withTimeoutOrNull(5_000) { seedResumeFromStoredPositions(streamId, startOverrideMs) }
            if (_ui.value.bundle?.renditions?.firstOrNull()?.playback?.streamId == streamId) return@launch
            // A pasted direct link, staged under its opaque key by the search
            // screen: no redirector, no server round-trip, no resume history —
            // the address itself is the whole ladder, one rung.
            store.peekDirectUrl(streamId)?.let { directUrl ->
                beginBundle(
                    directPlaybackBundle(streamId, directUrl),
                    title,
                    resumeKey = streamId,
                    overrideMs = startOverrideMs,
                    isQualitySwitch = isQualitySwitch,
                )
                return@launch
            }
            val vipPass = syncAccountRepository.currentVipPass()
            val baseUrl = apiProvider.currentBaseUrl()
            val playUrl = withVipPass(
                streamRedirectUrl(baseUrl, streamId),
                // Session 123: the VIP pass rides the URL because the player
                // follows the 302 outside this process — a header cannot ride
                // along, and the sync key must never be handed to a file host
                // on a redirect. A guest or free account sends no pass.
                vipPass,
            )
            // Auto (3 Dec 2026, Doraemon): when the detail screen staged
            // the whole ladder for an Auto tap, the bundle carries every
            // rung — tapped rung first, the rest in staged order — so the
            // failover machine can walk the ladder when a rung stalls
            // instead of handing off after the one rung's runner-ups run
            // out. An explicit band tap stages auto=false and keeps the
            // single-rung bundle: a decision outranks the ladder. A
            // manifest-mime handle (Live TV) also keeps the single rung:
            // its ladder is a channel, not a quality ladder.
            val autoPlan = store.peekAutoLadder(streamId)
            val manifestMime = store.peekManifestMime(streamId)
            val bundle = if (autoPlan != null && autoPlan.auto && manifestMime == null &&
                autoPlan.rungs.size > 1 && autoPlan.rungs.any { it.streamId == streamId }
            ) {
                val orderedRungs = autoPlan.rungs.sortedWith(
                    compareBy { it.streamId != streamId },
                )
                PlaybackBundle.forAutoLadder(title, orderedRungs) { handle ->
                    withVipPass(streamRedirectUrl(baseUrl, handle), vipPass)
                }
            } else {
                // Runner-ups of this rung, staged by the detail screen: handles only, so a
                // 403 mid-play costs one silent hop instead of a dialog and a quality drop.
                // The manifest MIME, staged by the Live TV screen for a channel: without
                // it a bare handle classifies as progressive and an HLS playlist meets
                // the progressive reader (Robo #4). A handle with no entry — a movie,
                // a deep link — passes null and builds exactly as before.
                PlaybackBundle.forStreamHandle(streamId = streamId, playUrl = playUrl,
                                               title = title,
                                               mimeType = manifestMime,
                                               backupHandles = store.peekFailover(streamId))
            }
                .withStagedTarget(streamId)
                .withStagedCoverage(streamId)
                .withStagedTracks(streamId)
                .withStagedSegments(streamId)
                .withStagedHeaders(streamId)
            beginBundle(bundle, title, resumeKey = streamId, overrideMs = startOverrideMs, isQualitySwitch = isQualitySwitch)
        }
    }

    /**
     * The route carries one opaque handle, but the detail screen staged which work and which
     * episode that handle is. Stamping that onto the bundle is what lets the service decide
     * that an END has a successor at all, and what gives binge pre-caching a post id to look
     * the successor's ladder up by. A handle with no staged scope (a deep link) keeps the
     * route bundle's empty target, so it behaves exactly as before.
     */
    private fun PlaybackBundle.withStagedTarget(streamId: String): PlaybackBundle {
        val scope = store.peekWorkRef(streamId) ?: return this
        if (scope.postId <= 0) return this
        return copy(
            target = PlayTarget(
                kind = if (scope.episode > 0) "episode" else "work",
                id = scope.postId,
                workKey = scope.workRef.takeIf { it.isNotBlank() },
                workType = scope.workType,
                season = scope.season,
                episode = scope.episode,
            ),
        )
    }

    /**
     * The coverage the detail screen staged for this handle (plan §5 step 13): the
     * print's episode boundaries and chapter titles, from the v2 bundle. A handle
     * launched the old way has none staged, so the rendition keeps the default empty
     * coverage — the scrubber draws no ticks, exactly as before.
     */
    private fun PlaybackBundle.withStagedCoverage(streamId: String): PlaybackBundle {
        val coverage = store.peekCoverage(streamId) ?: return this
        val first = renditions.firstOrNull() ?: return this
        return copy(renditions = listOf(first.copy(coverage = coverage)) + renditions.drop(1))
    }

    /**
     * The subtitle tracks the detail screen staged for this handle (Gap A3).
     * A handle launched the old way has none staged, so the rendition keeps
     * the default empty tracks — the subtitle sheet simply offers nothing
     * extra, exactly as before.
     */
    private fun PlaybackBundle.withStagedTracks(streamId: String): PlaybackBundle {
        val tracks = store.peekTracks(streamId)
        if (tracks.isEmpty()) return this
        val first = renditions.firstOrNull() ?: return this
        return copy(renditions = listOf(first.copy(tracks = TracksInfo(subtitles = tracks))) + renditions.drop(1))
    }

    /**
     * The Skip Intro / Skip Recap windows (MX #4) the detail screen staged
     * for this handle, stamped onto the bundle the same way its coverage
     * is. A handle launched the old way has none staged, so the bundle
     * keeps the default empty list — no button, exactly as before.
     */
    private fun PlaybackBundle.withStagedSegments(streamId: String): PlaybackBundle {
        val segments = store.peekSegments(streamId)
        if (segments.isEmpty()) return this
        return copy(segments = segments)
    }

    /**
     * G1 (9 Dec 2026): the per-URL headers the detail screen staged for
     * this handle (from the v2 bundle's own rendition), stamped onto the
     * rendition that plays it. The staged headers are the fresher fact —
     * fetched at Play-press time — so they win over headers the ladder
     * rung already carried. A handle launched the old way has none
     * staged, so the bundle keeps whatever the ladder gave it (usually
     * nothing), exactly as before. Only the launched rung is stamped:
     * the other rungs keep their own ladder headers.
     */
    private fun PlaybackBundle.withStagedHeaders(streamId: String): PlaybackBundle {
        val staged = store.peekHeaders(streamId)
        if (staged.isEmpty()) return this
        return copy(
            renditions = renditions.map { rendition ->
                if (rendition.playback.streamId == streamId) {
                    rendition.copy(playback = rendition.playback.copy(httpHeaders = staged))
                } else {
                    rendition
                }
            },
        )
    }

    /**
     * Route path `player_local/{uri}/{title}`: a finished public download. The bytes are on
     * this device, so no redirector and no upstream origin is involved — the bundle carries
     * the local content/file URI and every other control surface behaves exactly as usual.
     */
    fun startLocalUri(uri: String, title: String, startMs: Long = 0L) {
        val clean = uri.trim()
        if (clean.isEmpty()) return
        if (_ui.value.bundle?.renditions?.firstOrNull()?.playback?.playUrl == clean) return
        val extension = Uri.parse(clean).lastPathSegment?.substringAfterLast('.')?.lowercase()
        val mime = extension?.let {
            android.webkit.MimeTypeMap.getSingleton().getMimeTypeFromExtension(it)
        }
        val bundle = PlaybackBundle(
            session = SessionInfo(id = "local-${clean.hashCode().toString(16)}"),
            target = PlayTarget(kind = "local", id = 0),
            renditions = listOf(
                PlaybackRendition(
                    rank = 1,
                    print = PrintInfo(label = "Downloaded"),
                    playback = PlaybackInfo(
                        playUrl = clean,
                        streamId = "local",
                        label = "Saved to device",
                        protocol = "progressive",
                        mimeType = mime,
                        resumable = true,
                        kind = "direct",
                        playabilityWire = "stream",
                    ),
                ),
            ),
        )
        // 7 Dec 2026 (build 2817): a paused local file lost its position
        // after a force-stop — rememberResume banks it in the local store,
        // but this entry point never seeded it back, so a fresh process
        // always started at 0:00. Seed it first, as the stream path does;
        // a hung lookup never holds back Play (five seconds, then start).
        // Reverse reuse (8 Dec 2026): the caller may carry a newer
        // work-scoped position (a stream resume) than this file's own
        // local seed — take the newer of the two, never move backwards.
        // The merged seed rides the normal offer/loadNow flow, so a
        // resume over the threshold still asks, exactly like a stream.
        viewModelScope.launch {
            withTimeoutOrNull(5_000) { seedResumeFromStoredPositions(clean, null) }
            ResumeSeed.newerSeed(resumeByTarget[clean], null, startMs.takeIf { it > 0 })
                ?.let { resumeByTarget[clean] = it }
            beginBundle(bundle, title, resumeKey = clean)
        }
    }

    /**
     * One rung, no server: a pasted .mp4/.m3u8 address staged under its opaque
     * key. The shape mirrors [startLocalUri] — the player already knows how to
     * play a bundle whose only rendition is a direct file — with two honest
     * differences: `resumable` is false, because the address is unprobed and
     * the player must not claim a Range resume it never measured; and the
     * protocol and mime come from the address itself, so Media3 picks the
     * right reader for a playlist versus a single file.
     *
     * The staged data rides the same key: headers (a pasted link's, or a
     * recipe's per-URL headers), coverage, tracks and segments.
     *
     * Hybrid recipe engine (10 Dec 2026): the staged recipe plan rides it
     * too — the plan is what lets a mid-play expiry re-mint the SAME recipe
     * instead of re-pressing a URL whose window already closed. A
     * non-recipe key simply has no plan, exactly as before.
     */
    /**
     * Hybrid recipe engine (10 Dec 2026): the mid-play re-mint the
     * service requested when a recipe-minted URL expired. Re-runs the
     * SAME recipe that minted the playing URL (never a different one
     * mid-title), swaps the fresh URL + headers into the rendition in
     * place, and re-loads at the saved position. The failover machine's
     * cap bounds how often the service asks; a re-mint that fails hands
     * off as EXPIRED_LINK with the `expired` report sent, so the server
     * learns the recipe's mint went stale.
     */
    private fun handleRecipeRemint(request: PlayerSessionStore.RecipeRemintRequest) {
        viewModelScope.launch {
            val runner = recipeRunner()
            val minted = runner.remintPlan(request.plan)
            if (minted == null) {
                request.plan.remintRecipe()?.let { runner.reportExpired(request.plan, it) }
                store.markGaveUp("This link expired and could not be refreshed", HandoffWhy.EXPIRED_LINK)
                return@launch
            }
            val current = store.renditions().getOrNull(request.index) ?: return@launch
            val fresh = current.copy(
                playback = current.playback.copy(
                    playUrl = minted.fileUrl,
                    httpHeaders = minted.headers,
                ),
            )
            store.replaceRendition(request.index, fresh)
            val title = _ui.value.pendingTitle ?: _ui.value.activeRendition?.displayLabel() ?: Brand.name
            store.requestLoad(title = title, resumePositionMs = request.positionMs)
        }
    }

    /**
     * Hybrid recipe engine (10 Dec 2026): the runner for one re-mint.
     * Built per request because the report call needs the live API
     * client (`apiProvider.current()` is suspend); the runner holds no
     * state between plays, so a fresh one is the honest shape.
     */
    private suspend fun recipeRunner(): RecipeRunner {
        val reporter = RecipeReporter(
            api = apiProvider.current(),
            scope = viewModelScope,
            deviceId = DeviceIdentity.recipeReportDeviceId(appContext),
            appVersion = Brand.versionCode.toString(),
        )
        return RecipeRunner(reporter = reporter)
    }

    private fun directPlaybackBundle(key: String, url: String): PlaybackBundle {
        val isHls = directVideoIsHls(url)
        return PlaybackBundle(
            session = SessionInfo(id = key),
            target = PlayTarget(kind = "direct", id = 0),
            renditions = listOf(
                PlaybackRendition(
                    rank = 1,
                    print = PrintInfo(label = "Direct link"),
                    playback = PlaybackInfo(
                        playUrl = url,
                        streamId = key,
                        label = directVideoTitle(url),
                        protocol = if (isHls) "hls" else "progressive",
                        mimeType = directVideoMime(url),
                        resumable = false,
                        kind = "direct",
                        playabilityWire = "stream",
                    ),
                ),
            ),
        ).withStagedHeaders(key)
            .withStagedCoverage(key)
            .withStagedTracks(key)
            .withStagedSegments(key)
            .copy(recipePlan = store.peekRecipePlan(key))
    }

    /**
     * The stored position for the scope this handle is about to play, in the one place this
     * player already looks. [ResumeSeed] owns the precedence; what lives here is the two reads
     * and the write into [resumeByTarget] — the same map a position on THIS device writes.
     *
     * Nothing is re-ordered and nothing blocks the play button on it: both lookups are local
     * Room reads that only run when this process has no live position to offer, so a slow
     * account row cannot hold back playback, and a playback the detail screen could not name
     * has nothing to look up at all.
     */
    private suspend fun seedResumeFromStoredPositions(resumeKey: String, explicitStartMs: Long?) {
        if (explicitStartMs != null) return
        val existing = resumeByTarget[resumeKey]
        val scope = store.peekWorkRef(resumeKey)
        if (scope == null) {
            // A local file has no work ref for Room or the sync account to hang a
            // position on — its resume lives in the local store instead, and only
            // a device address may read it (a staged direct-URL key never does).
            if (!isLocalResumeUri(resumeKey)) return
            val localMs = localResumeRepository.positionFor(resumeKey) ?: return
            val seed = if (existing == null) {
                ResumeSeed.seedFor(explicitStartMs, existing, null, localMs)
            } else {
                // Session 126 (audit bug d): the position moved elsewhere — take the
                // newer row, never move the seed backwards.
                ResumeSeed.newerSeed(existing, null, localMs)
            } ?: return
            // Re-checked: write only while the map still holds the value this decision
            // was based on — a position measured while this lookup was running outranks it.
            if (resumeByTarget[resumeKey] == existing) resumeByTarget[resumeKey] = seed
            return
        }
        val syncedMs = if (syncSignedIn) {
            syncAccountRepository.resumePositionMs(scope.workRef, scope.season, scope.episode)
        } else {
            null
        }
        val localMs = watchHistoryDao.findScope(scope.workRef, scope.season, scope.episode)
            ?.positionMs
        val seed = if (existing == null) {
            ResumeSeed.seedFor(explicitStartMs, existing, syncedMs, localMs)
        } else {
            ResumeSeed.newerSeed(existing, syncedMs, localMs)
        } ?: return
        // Re-checked: a position measured while these lookups were running outranks either row.
        if (resumeByTarget[resumeKey] == existing) resumeByTarget[resumeKey] = seed
    }

    // ── The visible quality switch (Auto + one row per rung of this scope) ─────────

    /**
     * The ladder of the scope being watched. Held here rather than re-read from the store on
     * every tap because Auto moves playback onto a rung whose handle the detail screen never
     * staged a ladder under — the plan belongs to the scope, not to the launched address.
     */
    private var ladderPlan: PlayerSessionStore.AutoLadderPlan? = null

    /** The rung the server called best-and-playable, remembered so "Auto" can return to it. */
    private var autoRungHandle: String? = null

    /**
     * The device/network-aware start band for Auto (8 Dec 2026): phone 720p,
     * tablet 1080p, slow link 480p — fitted to this ladder, null when the
     * ladder is empty. The reads are the platform's own: smallest screen
     * width for the tablet bucket (the sw600dp cutoff, not the width the
     * screen happens to be showing now) and the estimated downstream
     * bandwidth for slowness (unknown is not slow). The viewer's own
     * default, when set, outranks this inside [resolveStartBandDetailed]; this only
     * names the default Auto starts from.
     */
    private fun autoDefaultBandFor(rungBands: List<String>): String? {
        val smallestWidthDp = appContext.resources.configuration.smallestScreenWidthDp
        val downstreamKbps = connectivityProbe.downstreamBandwidthKbps()
        return AutoDefaultQuality.clampToLadder(
            AutoDefaultQuality.autoDefaultBand(
                isTablet = AutoDefaultQuality.isTablet(smallestWidthDp),
                isSlowNetwork = AutoDefaultQuality.isSlowNetwork(downstreamKbps),
            ),
            rungBands,
        )
    }

    /** Read the staged ladder for the address now playing, if this scope has one. */
    private fun armQualityChoices() {
        val handle = _ui.value.activeRendition?.playback?.streamId?.trim()?.takeIf { it.isNotEmpty() }
            ?: return
        if (handle == "local") {
            armLocalQualityChoices()
            return
        }
        val staged = store.peekAutoLadder(handle) ?: return
        // The detail screen already gates what it stages, but a deep link or a membership
        // that lapsed mid-session could still hand us a premium rung. The player applies the
        // same rule at the point the switch is built, so no premium choice is ever offered.
        val rungs = staged.rungs.filter { VipQualityGate.allowsBand(it.band, premiumAccess, freeQualityCap) }
        if (rungs.isEmpty()) return
        // The standing default band (plan §5 step 10): an explicit tap outranks it, it
        // outranks Auto's pick, and a band missing from this ladder is ignored. The
        // auto default (8 Dec 2026) replaces the flat 480p start when the viewer
        // never picked a default: phone 720p, tablet 1080p, slow link 480p — the
        // viewer's own default, when set, still wins inside resolveStartBandDetailed.
        // G5 (9 Dec 2026): the detailed resolver names which path chose the
        // start rung, and the staged band only wins when the staging says
        // it was an explicit tap — a Play-button winner's 1080p no longer
        // outranks the auto default. The log line below is the one the
        // next Revyl-style report reads to name the path that fired.
        val autoDefault = autoDefaultBandFor(rungs.map { it.band })
        val decision = resolveStartBandDetailed(
            stagedStartBand = staged.startBand,
            stagedAuto = staged.auto,
            defaultBand = defaultQualityBand,
            rungBands = rungs.map { it.band },
            defaultBandSet = defaultQualitySet,
            autoDefaultBand = autoDefault,
            stagedExplicit = staged.explicitStart,
        )
        val (startBand, auto) = decision.band to decision.auto
        // Data Saver caps the start on mobile data — 480p when the ladder has it —
        // and the auto pointer with it, so Auto cannot quietly start above the cap.
        // The rungs themselves are untouched: the viewer can still switch up.
        // Frame-audit P2 (29 Nov 2026): the cap NEVER applies to an explicit
        // start — a band the viewer tapped is a decision, and a decision
        // outranks the saver. The cap is Auto's own pick only.
        val onWifi = connectivityProbe.current() == NetworkClass.WIFI
        val cappedStartBand = if (staged.explicitStart) {
            startBand
        } else {
            DataSaver.capBand(startBand, rungs.map { it.band }, dataSaver, onWifi)
        }
        val cappedAutoBand = staged.autoBand
            ?.takeIf { band -> rungs.any { it.band == band } }
            ?.let { DataSaver.capBand(it, rungs.map { it.band }, dataSaver, onWifi) }
        // G5 (9 Dec 2026): one line per arm, naming the path that chose the
        // start rung — the next Revyl-style report reads this, not the rung.
        Log.d(
            "PlayerViewModel",
            "auto-start: $cappedStartBand auto=$auto source=${decision.source.label} " +
                "staged=${staged.startBand} autoDefault=$autoDefault" +
                if (cappedStartBand != startBand) " (Data Saver capped from $startBand)" else "",
        )
        val plan = staged.copy(
            rungs = rungs,
            startBand = cappedStartBand,
            auto = auto,
            autoBand = cappedAutoBand,
        )
        ladderPlan = plan
        // A1: a non-Auto start band is a decision (explicit tap or standing
        // default), so it pins the variant too; an Auto start clears any
        // stale pin. Re-applied on every re-arm, so a failover hop onto a
        // backup handle keeps the pin — the staged plan for the new handle
        // carries the same auto flag selectQualityBand staged it with.
        manualVideoBand = if (plan.auto) null else plan.startBand
        applyVideoSizeConstraint(manualVideoConstraint(plan.auto, plan.startBand))
        if (plan.auto) autoRungHandle = staged.startBand?.let { band ->
            // The same cap as the start band above: Auto's first rung is the
            // capped one on mobile data, not the staged one above it.
            val capped = DataSaver.capBand(band, rungs.map { it.band }, dataSaver, onWifi)
            plan.rungs.firstOrNull { it.band == capped }?.streamId
        } ?: handle
        _ui.update {
            it.copy(
                qualityRungs = plan.rungs,
                qualityBand = plan.startBand ?: it.qualityBand,
                qualityAuto = plan.auto,
                // Frame-audit P2: the player says so when Data Saver capped
                // the start — the Quality sheet names the capped start, so
                // the viewer knows why Auto began at 480p instead of
                // guessing. An explicit start is never capped, so never set.
                dataSaverCappedStart = !staged.explicitStart && cappedStartBand != startBand,
            )
        }
    }

    /**
     * Device-proof quality failure (7 Dec 2026, Revyl build 2811): the
     * in-player options menu's "Quality: Auto" row closed without ever
     * opening a quality list on a downloaded file — tapped four times.
     * showQualitySheet returns silently when qualityRungs is empty, and
     * the rungs are empty for a local file because nothing is ever staged
     * for it (peekAutoLadder("local") is null, so armQualityChoices
     * returned before arming anything). A downloaded file has one
     * quality — the file itself — so arm it as a single rung: the sheet
     * then opens with Auto selected, the one rung, and the note the More
     * sheet already promises ("the sheet itself explains a single-rung
     * title"). Tapping the rung is a no-op (selectQualityBand returns
     * early on the same streamId) and tapping Auto keeps Auto. No cap
     * applies: a file on the device is not a download, so Data Saver
     * has nothing to cap.
     */
    private fun armLocalQualityChoices() {
        val rendition = _ui.value.activeRendition ?: return
        val band = rendition.print.label?.takeIf { it.isNotBlank() } ?: "Downloaded"
        val rung = LadderRung(
            band = band,
            streamId = "local",
            label = rendition.playback.label?.takeIf { it.isNotBlank() } ?: "Saved to device",
            isHls = false,
        )
        val plan = PlayerSessionStore.AutoLadderPlan(
            rungs = listOf(rung),
            startBand = band,
            auto = true,
            autoBand = band,
            explicitStart = false,
        )
        ladderPlan = plan
        autoRungHandle = "local"
        // A1: a local file is one variant under Auto — no pin, and any
        // stale pin from the previous title is cleared.
        manualVideoBand = null
        applyVideoSizeConstraint(null)
        // G5 (9 Dec 2026): the local file is its own start rung — one line,
        // same shape as the staged path, so the report can name it too.
        Log.d("PlayerViewModel", "auto-start: $band auto=true source=local file")
        _ui.update {
            it.copy(
                qualityRungs = plan.rungs,
                qualityBand = plan.startBand,
                qualityAuto = true,
                dataSaverCappedStart = false,
            )
        }
    }

    /**
     * Screenshot pass 4 (1 Dec 2026): the position a switch or a retry resumes from.
     *
     * The old code read only the MediaController's current position — which is 0 while a
     * load has not started yet. On a stalled resume load (the viewer stopped at 1:43,
     * the re-entry load never reached READY, the stuck card offers "Play at 480p"),
     * the 480p switch therefore restarted at 0:00 instead of 1:43. The remembered
     * resume point for the active key is the truth then: rememberResume wrote it on
     * exit and the entry seed refreshed it from the history row / sync account. A live
     * position still wins whenever the controller has one, so a mid-scene switch is
     * exact; the remembered point only covers the never-started load. Edge, accepted:
     * a deliberate seek back to 0:00 followed by a stalled switch resumes at the
     * remembered point instead of 0 — the viewer can seek back, and the alternative
     * is losing the resume point entirely.
     */
    private fun switchPositionMs(): Long {
        controller?.takeIf { it.isConnected }?.currentPosition?.takeIf { it > 0 }?.let { return it }
        // PL-16 (7 Dec 2026): the ticker's last played position — the
        // in-memory truth on a switch, where the remembered point is
        // empty (its seed runs inside startStreamHandle, after this read).
        lastPlayingPositionMs.takeIf { it > 0 }?.let { return it }
        activeResumeKey?.let { resumeByTarget[it] }?.takeIf { it > 0 }?.let { return it }
        return _ui.value.positionMs
    }

    /**
     * Choose a rung, or give the choice back to Auto ([band] = `auto`).
     *
     * The position is carried over, which is the whole point of a quality switch: a viewer
     * who asks for Full HD mid-scene must not be sent back to the beginning. Switching to a
     * rung means starting playback on that rung's own handle — the address is still only ever
     * ours, and the ladder plus that rung's runner-ups are re-staged under it first so a CDN
     * that refuses still hops silently instead of showing an error.
     */
    fun selectQualityBand(band: String?) {
        val plan = ladderPlan ?: return
        val wantedAuto = band.isNullOrBlank() || band.equals(LadderForScope.AUTO, ignoreCase = true)
        val targetBand = if (wantedAuto) {
            autoRungHandle?.let { handle -> plan.rungs.firstOrNull { it.streamId == handle }?.band }
                ?: plan.startBand
        } else {
            band
        }
        val rung = plan.rungs.firstOrNull { it.band == targetBand }
        if (rung == null) {
            // Audit bug (b): the old code returned silently, so a tap on a band the
            // scope does not offer did nothing at all — no switch, no message. The
            // viewer is told, in the same snackbar every other player message uses.
            viewModelScope.launch {
                _events.emit(PlayerEvent.Message("That quality is not offered for this title"))
            }
            return
        }
        if (!VipQualityGate.allowsBand(rung.band, premiumAccess, freeQualityCap)) {
            viewModelScope.launch {
                _events.emit(PlayerEvent.Message(VipQualityGate.lockedMessage(freeQualityCap)))
            }
            return
        }
        val active = _ui.value.activeRendition
        val auto = wantedAuto
        store.autoQuality.configure(plan.rungs, rung.band, auto)
        store.setAutoBand(if (auto) store.autoQuality.currentBand else null)
        // Frame-audit P2: a manual rung tap is an explicit choice — it
        // clears any "Data Saver capped the start" note, since the viewer
        // has now chosen the rung themselves.
        _ui.update { it.copy(qualitySheetVisible = false, qualityBand = rung.band, qualityAuto = auto, dataSaverCappedStart = false) }
        // A1: a manual pick pins the in-manifest variant at this band's
        // height; re-selecting Auto clears the pin so Media3 adapts freely
        // again. Applied before the same-rung early return below: picking
        // the rung already playing still pins it — the old code returned
        // silently there, which would have left the variant unpinned.
        // The pin cannot fight Auto: a manual pick configures Auto off
        // (store.autoQuality.configure above), and Auto re-arms only when
        // the pin is cleared here.
        manualVideoBand = if (auto) null else rung.band
        applyVideoSizeConstraint(manualVideoConstraint(auto, rung.band))
        if (rung.streamId == active?.playback?.streamId) return

        val title = _ui.value.pendingTitle ?: active?.displayLabel() ?: Brand.name
        // Screenshot pass 4 (1 Dec 2026): the switch position comes from
        // switchPositionMs, not the controller alone — a stalled resume
        // load reports 0 from the controller and would restart at 0:00.
        val positionMs = switchPositionMs()
        ladderPlan = PlayerSessionStore.AutoLadderPlan(plan.rungs, rung.band, auto)
        store.stageFailover(rung.streamId, rung.backupHandles)
        // Frame-audit P2: an in-player rung tap is explicit too — a later
        // re-arm must not cap the rung the viewer just chose.
        store.stageAutoLadder(rung.streamId, plan.rungs, rung.band, auto, explicitStart = !auto)
        // The work did not change, only its address: carry the staged handle over, so a
        // quality switch (or a silent hop onto this rung's runner-up) keeps reporting resume
        // points against the same scope the detail screen named.
        store.peekWorkRef(active?.playback?.streamId)?.let { scope ->
            store.stageWorkRef(rung.streamId, scope)
            rung.backupHandles.forEach { store.stageWorkRef(it, scope) }
        }
        // D-35: carry the display metadata with the scope, so the loading state after a
        // quality switch still shows the poster instead of a black void.
        store.peekTitleMeta(active?.playback?.streamId)?.let { meta ->
            store.stageTitleMeta(rung.streamId, meta)
            rung.backupHandles.forEach { store.stageTitleMeta(it, meta) }
        }
        // PL-4 (player polish): a quality pick used to switch with no word —
        // the viewer could not tell whether the tap had landed. The toast
        // names the rung (or Auto) and fires only on a real switch: the
        // same-rung early return above stays silent, and the not-offered /
        // locked returns above already speak for themselves.
        val label = if (auto) "Auto" else rung.band
        viewModelScope.launch { _events.emit(PlayerEvent.Message("Quality: $label")) }
        startStreamHandle(rung.streamId, title, startOverrideMs = positionMs.takeIf { it > 1_000 }, isQualitySwitch = true)
    }

    fun showQualitySheet() {
        if (_ui.value.qualityRungs.isEmpty()) return
        _ui.update { it.copy(qualitySheetVisible = true) }
    }

    fun hideQualitySheet() {
        _ui.update { it.copy(qualitySheetVisible = false) }
    }

    /** The Quality sheet's Data Saver row (Session 126): one tap, persisted, felt at once. */
    fun toggleDataSaver() {
        viewModelScope.launch { settingsRepository.saveDataSaver(!dataSaver) }
    }

    /**
     * MX idea #3: one tap on the top-bar HW/SW chip. The store is the
     * in-process truth — the service rebuilds the player in the new mode
     * at once, keeping the position — and the choice is persisted for the
     * next play. The mirror is written synchronously so a double-tap
     * reads the live value, not the collection's echo.
     */
    fun toggleDecoderMode() {
        val next = decoderMode.other()
        decoderMode = next
        store.setDecoderMode(next)
        viewModelScope.launch { settingsRepository.saveDecoderMode(next.name) }
    }

    /**
     * SC.24: share a moment — the title, the timestamp, and the app's own deep link,
     * handed to the share sheet by the screen. A local file has no stream handle to
     * link to, so there is nothing to share: the row is hidden for local bundles and
     * this guard is the second door.
     */
    fun shareMoment() {
        val streamId = _ui.value.activeRendition?.playback?.streamId?.trim()?.takeIf { it.isNotBlank() }
            ?: return
        if (streamId == "local") return
        val title = _ui.value.pendingTitle ?: _ui.value.activeRendition?.displayLabel() ?: Brand.name
        val text = ShareMoment.shareText(title, _ui.value.positionMs, DeepLinks.streamUri(streamId, title))
        viewModelScope.launch { _events.emit(PlayerEvent.ShareMoment(text)) }
    }

    private fun beginBundle(
        bundle: PlaybackBundle,
        title: String,
        resumeKey: String,
        overrideMs: Long? = null,
        // PL-10 (player polish): a mid-play quality switch is a new address
        // for the same scene, not a new start — the load must not re-arm
        // the start phase or the deadline clock (see [loadNow]).
        isQualitySwitch: Boolean = false,
    ) {
        // 7 Dec 2026 (build 2817): a new address is a new item — its
        // seekability is unknown until it reports, so the latch resets here.
        seekableLatch = false
        // B5: starting any playback is the first play — the first-run Pick 3
        // card waits for it, so a first play from Live TV or a detail page
        // unlocks it too. Fire-and-forget; the write is idempotent.
        viewModelScope.launch {
            runCatching { settingsRepository.setFirstBrowseDone(true) }
        }
        // A new file starts with no segment: the old A-B points are positions in a
        // different file. A quality switch keeps the same work, season, episode and
        // title, so the segment survives it — the range is in the file, not the
        // address. The scope key is the target plus the title, because a deep link
        // carries the empty target and only its title tells it apart.
        val scopeKey = "${bundle.target.kind}:${bundle.target.id}:${bundle.target.season}:${bundle.target.episode}:$title"
        if (abRepeatScopeKey != scopeKey) {
            _ui.update { it.copy(abRepeat = AbRepeat()) }
            lastAbLoopAtMs = null
            abRepeatScopeKey = scopeKey
            // PL-16: a new file starts at 0 — the old file's last played
            // position must not ride into a switch or a retry on it.
            lastPlayingPositionMs = 0L
        }
        store.installBundle(bundle)
        activeResumeKey = resumeKey
        // The live flag for this bundle: the Live TV tap staged the handle,
        // every other launch path staged nothing. Read here, once per
        // bundle, not in the ticker — the store is in-memory and keyed by
        // handle, and the ticker must not re-decide it 5 times a second.
        stagedLiveChannel = bundle.renditions.firstOrNull()?.playback?.streamId
            ?.let { store.isLiveChannel(it) } == true
        // Gap A3: the bundle's own SRT/VTT subtitle loads into the overlay
        // here (and again when the tracks report, below) — the preference
        // may not be in state yet at install time, and the fire-once gate
        // makes the second call a no-op when the first already ran.
        applyBundleCustomSubtitle()
        // D-35 / PL-11: publish the title's display metadata and the series scope for
        // this bundle — the loading state shows the staged poster, the More sheet
        // shows its series rows only for a series scope. A deep link or a local file
        // has nothing staged, so the poster clears and the rows hide, honestly.
        val meta = store.peekTitleMeta(resumeKey)
        _ui.update {
            it.copy(
                posterUrl = meta?.posterUrl,
                titleYear = meta?.year,
                castNames = meta?.castNames.orEmpty(),
                isSeriesScope = EpisodeProgression.seriesLikeWorkType(bundle.target.workType) ||
                    bundle.target.episode > 0,
            )
        }
        val resume = resumeByTarget[resumeKey] ?: 0L
        when {
            // A quality switch lands on a new address mid-scene: the position is the one
            // thing it must not lose, so it is an override, never a "resume from?" prompt.
            overrideMs != null -> loadNow(
                title, resumeKey, resumePosition = 0, override = overrideMs,
                isQualitySwitch = isQualitySwitch,
            )

            resume > RESUME_PROMPT_THRESHOLD_MS ->
                _ui.update { it.copy(resumeOfferMs = resume, pendingResumeKey = resumeKey, pendingTitle = title) }

            // Below the ask threshold the position is still real — a 4 s stop
            // resumes silently at 4 s instead of being thrown away. The
            // threshold only decides whether to ASK, never whether to keep.
            else -> loadNow(title, resumeKey, resumePosition = resume, override = null)
        }
    }

    private fun loadNow(
        title: String,
        resumeKey: String,
        resumePosition: Long,
        override: Long?,
        // PL-10 (player polish): a mid-play quality switch is a new address
        // for the same scene, not a new start — see the clock-arming guard
        // below.
        isQualitySwitch: Boolean = false,
    ) {
        // P-1 (emulator audit): speed is per-title, not per-session. The
        // controller outlives the title, so a 2x choice on one title rode
        // into the next with no indication. A new title resets to 1.0; a
        // retry or a quality switch (same title) keeps the viewer's choice.
        // onPlaybackParametersChanged mirrors the reset into ui.speed.
        if (title != _ui.value.pendingTitle) {
            controller?.let { c ->
                if (c.playbackParameters.speed != 1f) c.playbackParameters = PlaybackParameters(1f)
            }
        }
        store.requestLoad(title = title, resumePositionMs = resumePosition, startOverrideMs = override)
        // PL-10 (player polish): a mid-play quality switch is a new address
        // for the same scene, not a new start — the start phase and the
        // deadline clock stay where they were (the ticker already keeps
        // lastFirstFrameMs across the switch, so the phase stays NONE and
        // the give-up deadline does not re-arm). A fresh load re-arms
        // everything, as before.
        if (!isQualitySwitch) {
            // Salaar (2026-11-13): the start clock arms in the ticker when
            // Media3 holds a URL, not here — the tap is not the load. Record
            // the request time only, so a load that never reaches Media3 still
            // gives up at thirty seconds (see the ticker's fallback).
            loadRequestedAtMs = SystemClock.elapsedRealtime()
            startAttemptAtMs = null
            startClockPending = true
        }
        playedReportHandle = null // a new attempt may play a handle that already failed
        // Session 155: a new attempt starts with no start error — a stale
        // one from the last attempt must not ride into its give-up report.
        store.clearStartError()
        // PL-3: ask the probe at the moment of the load — offline at start shows the
        // offline card with Retry at once, not the 30-second deadline card. A retry
        // re-asks, so the card clears the moment the network is back.
        val offlineNow = connectivityProbe.current() == NetworkClass.NONE
        _ui.update {
            it.copy(
                resumeOfferMs = null,
                pendingResumeKey = null,
                giveUp = null,
                pendingTitle = title,
                startElapsedMs = if (isQualitySwitch) it.startElapsedMs else 0,
                // P-3: same reset as the stage clock — the notice's elapsed
                // line counts from the new request, not the last attempt.
                startRequestElapsedMs = if (isQualitySwitch) it.startRequestElapsedMs else 0,
                deadlineGiveUp = false,
                isOffline = offlineNow,
                // PL-3 (player polish): a fresh load is a new title or a new
                // attempt — a pill dismissed for the old scene must not stay
                // dismissed. A quality switch keeps the scene, so it keeps
                // the dismissals.
                dismissedSkipSegment = if (isQualitySwitch) it.dismissedSkipSegment else null,
                nextEpisodePillDismissed = if (isQualitySwitch) it.nextEpisodePillDismissed else false,
            )
        }
        activeResumeKey = resumeKey
        resumeByTarget[resumeKey] = resumePosition.coerceAtLeast(resumeByTarget[resumeKey] ?: 0L)
    }

    /** Answer to the "Resume from 12:34?" dialog (MX "resume playback" prompt). */
    fun resolveResume(resume: Boolean) {
        val ms = _ui.value.resumeOfferMs ?: return
        val key = _ui.value.pendingResumeKey ?: return
        val title = _ui.value.pendingTitle ?: Brand.name
        if (resume) {
            loadNow(title, key, resumePosition = ms, override = null)
        } else {
            resumeByTarget.remove(key)
            // "Start over" must also clear the durable store: the seed reads
            // the store, not the map, so leaving the entry means the next
            // Play offers the old position again — the stale 4:30 in 2829
            // Test 4 survived exactly this way once the pause write was lost.
            if (isLocalResumeUri(key)) {
                viewModelScope.launch(NonCancellable) {
                    localResumeRepository.removePosition(key)
                }
            } else {
                // Defect C (8 Dec 2026): the Room side of "Start over".
                // A server title's resume is seeded from the durable
                // stores — the Room synced_progress row, the Room
                // watch_history row, and the server progress — not from
                // the in-memory map, so clearing the map alone left the
                // next Detail open offering "Resume" at the old position.
                // Clear all three, mirroring
                // DetailViewModel.removeProgress(): the server first,
                // then the local rows, each best-effort, and the player
                // starts over either way. A title with no staged scope
                // (no workRef) has nothing durable to clear.
                val scope = store.currentSyncScope()
                val workRef = scope?.workRef?.takeIf { it.isNotBlank() }
                if (workRef != null && scope != null) {
                    viewModelScope.launch(NonCancellable) {
                        runCatching { syncAccountRepository.removeProgress(workRef = workRef, season = scope.season, episode = scope.episode) }
                        runCatching { watchHistoryDao.remove(workRef, scope.season, scope.episode) }
                        runCatching { syncedProgressDao.remove(workRef, scope.season, scope.episode) }
                    }
                }
            }
            loadNow(title, key, resumePosition = 0, override = null)
        }
    }

    /** "Play again from" — MX dialog to start at an arbitrary position. */
    fun playFrom(positionMs: Long) {
        val title = _ui.value.activeRendition?.displayLabel() ?: Brand.name
        val key = activeResumeKey ?: store.bundle.value?.target?.workKey ?: title
        loadNow(title, key, resumePosition = 0, override = positionMs.coerceAtLeast(0))
    }

    private fun rememberResume(forced: Boolean = true) {
        val c = controller ?: return
        val bundle = store.bundle.value ?: return
        // Write under the key every reader consults — the opened handle, not the work key.
        val key = activeResumeKey ?: bundle.target.workKey ?: c.currentMediaItem?.mediaId ?: return
        val pos = c.currentPosition
        // Resume is exact: any position past 0 is kept (the old 5 s floor threw
        // away a real stop 4 s in). A finished file still clears it.
        if (pos > 0 && pos < c.duration) resumeByTarget[key] = pos else resumeByTarget.remove(key)
        // A local file's position must survive the process: the in-memory map dies
        // with it, so a device address is also written to the local resume store
        // under the same guards (a finished file clears it).
        if (isLocalResumeUri(key)) {
            // 2829 Test 4 (paused at 2:00, offered 4:30): this write is the
            // only durable record of where the viewer stopped, and it was a
            // fire-and-forget launch — a Back press right after pausing clears
            // the ViewModel and cancels it, and the store keeps the previous
            // (later) value. Two guards: the duration is read here, before the
            // launch, so a controller reset cannot turn the save into a silent
            // no-op; and the launch is NonCancellable, so the edit runs to
            // completion even if the ViewModel is cleared under it.
            val duration = c.duration
            viewModelScope.launch(NonCancellable) {
                localResumeRepository.savePosition(key, pos, duration)
            }
        }
        reportResume(c, pos, forced)
    }

    /**
     * Tell the optional sync account where viewing is, at the same moment this class already
     * remembers it for itself. Three rules decide everything here, and all three live in
     * [SyncAccountRepository] rather than in this player:
     *  - the work is named by the handle the detail screen staged, never by a title, a row id
     *    or a work key. Nothing staged means nothing reported: a deep-linked playback has no
     *    provenable identity on the account surface, and guessing is not an option;
     *  - [forced] is a stop, a pause or a teardown — positions worth a request. Anything else
     *    goes through the fifteen-second gate, which is checked WITHOUT suspending so a
     *    twice-a-second tick costs one boolean and no coroutine at all;
     *  - a refusal is silent and cannot touch playback. Every failure path in the sync layer
     *    returns a value this function throws away, because a viewer mid-scene must never lose
     *    their picture to a resume-point upload.
     */
    private fun reportResume(c: MediaController, positionMs: Long, forced: Boolean) {
        val scope = store.currentSyncScope() ?: return
        if (positionMs <= 0L) return
        val durationMs = if (c.duration > 0) c.duration else _ui.value.durationMs
        rememberLocally(scope, positionMs, durationMs, forced)
        if (!syncSignedIn) return
        if (!forced && !syncAccountRepository.progressReportDue()) return
        viewModelScope.launch {
            // The progress report still rides to the server (resume depends
            // on it), but the finish-watch coin grant is gone with coins:
            // the server answers coins_earned 0 and no toast is shown.
            // 1-22 (precaution, not a proven fix): reportProgress can throw
            // outside its network try/catch — the Room mirror write after
            // the attempt is unguarded — and this launch runs on onCleared,
            // so a throw here is a hard kill at player exit, the event that
            // most likely tore the settings file. A failed report is already
            // silent by design; a thrown one must be too.
            runCatching {
                syncAccountRepository.reportProgress(
                    workRef = scope.workRef,
                    season = scope.season,
                    episode = scope.episode,
                    positionMs = positionMs,
                    durationMs = durationMs,
                    forced = forced,
                )
            }
        }
    }

    /**
     * Continue watching is a local fact, not an account feature: a guest who never signed in
     * still gets a rail. Writes ride the same forced-or-fifteen-seconds gate as the account
     * report (the tick calls this five times a second, so an ungated write would be a database
     * hammer), and a scope with no history row — a deep link this app never opened — updates
     * nothing rather than inventing a title.
     */
    private fun rememberLocally(
        scope: PlayerSessionStore.SyncScope,
        positionMs: Long,
        durationMs: Long,
        forced: Boolean,
    ) {
        val now = System.currentTimeMillis()
        if (!forced && now - lastHistoryWriteAt < HISTORY_WRITE_INTERVAL_MS) return
        lastHistoryWriteAt = now
        viewModelScope.launch {
            watchHistoryDao.recordPosition(
                workRef = scope.workRef,
                season = scope.season,
                episode = scope.episode,
                positionMs = positionMs,
                durationMs = durationMs,
                updatedAt = now,
            )
        }
    }

    /** Epoch millis of the last local history write; see [rememberLocally]. */
    private var lastHistoryWriteAt: Long = 0L

    /**
     * Bank a local file's position in the durable store while it plays.
     * [reportResume] returns early for local files (no sync scope), so until
     * now the store was only written on pause / sheet / end / teardown — a
     * force-stop mid-playback left whatever the last pause wrote standing,
     * however long ago that was (2829 Test 4: paused at 2:00, offered 4:30).
     * The ticker calls this five times a second, so the write rides the same
     * 15 s gate as [rememberLocally]; a pause still banks the exact point
     * through [rememberResume] and wins, because the gate is bypassed there
     * and the ticker stops the moment playback pauses. Streams never reach
     * here — the key must be a device address.
     */
    private fun rememberLocalPosition(c: MediaController, positionMs: Long, forced: Boolean) {
        val key = activeResumeKey ?: store.bundle.value?.target?.workKey
            ?: c.currentMediaItem?.mediaId ?: return
        if (!isLocalResumeUri(key)) return
        val now = System.currentTimeMillis()
        if (!forced && now - lastLocalResumeWriteAt < HISTORY_WRITE_INTERVAL_MS) return
        lastLocalResumeWriteAt = now
        val pos = positionMs
        val duration = c.duration
        if (pos > 0 && pos < duration) resumeByTarget[key] = pos else resumeByTarget.remove(key)
        viewModelScope.launch(NonCancellable) {
            localResumeRepository.savePosition(key, pos, duration)
        }
    }

    /** Epoch millis of the last local resume-store write; see [rememberLocalPosition]. */
    private var lastLocalResumeWriteAt: Long = 0L

    // ── Transport & value controls ───────────────────────────────────────────────

    fun togglePlayPause() {
        val c = controller ?: return
        // PL-2: a manual pause/play while a sheet is open takes over —
        // the sheet's close must not resume over the viewer's own choice.
        sheetPausedPlayback = false
        if (c.isPlaying) {
            rememberResume()
            c.pause()
        } else {
            if (c.playbackState == Player.STATE_IDLE) c.prepare()
            c.play()
        }
    }

    /**
     * 7 Dec 2026 (build 2817): seekability is a property of the media, not
     * of the moment. A tail-cued local file reports unseekable while Media3
     * resolves a seek (buffering while it reads the Cues at the file's
     * tail), and a +10 pressed in that window was dropped by the guard in
     * [seekBy]/[seekTo]. Once this item has reported seekable, the latch
     * holds it — Media3 queues a seek issued while buffering. Reset in
     * [beginBundle]: a new address is a new item, unknown until it reports.
     */
    private var seekableLatch = false

    /**
     * PL-13 (7 Dec 2026): the gate is Media3's own seekability, read
     * fresh from the controller — not the 200 ms-stale state. A seek on
     * unseekable media (tail-cued MKV, FLAG_DISABLE_SEEK_FOR_CUES) is a
     * silent no-op in Media3, so the functions report whether the seek
     * was actually applied and the gesture ripple only shows then.
     * Returns false when there is no controller, the media is
     * unseekable, or the lock is on.
     */
    fun seekBy(deltaMs: Long): Boolean {
        val c = controller ?: return false
        // Locked and live still refuse; seekability itself uses the latch.
        val s = _ui.value
        if (s.locked || s.isLive) return false
        if (!c.isCurrentMediaItemSeekable && !seekableLatch) return false
        // Media3 1.3.1's Player has no seekBy(); an absolute relative-position seek is equivalent.
        c.seekTo((c.currentPosition + deltaMs).coerceAtLeast(0L))
        return true
    }

    fun seekTo(positionMs: Long): Boolean {
        val c = controller ?: return false
        val s = _ui.value
        if (s.locked || s.isLive) return false
        if (!c.isCurrentMediaItemSeekable && !seekableLatch) return false
        c.seekTo(positionMs.coerceAtLeast(0))
        return true
    }

    /**
     * MX #4: jump past the segment the Skip button is offering — to the
     * window's end, or to the end of the file for an open-ended credits
     * window. A tap with no active segment, or no known target, is a
     * no-op: the button is only ever shown when both exist, so this is
     * defence, not a path the UI takes. The seek itself is the same
     * [seekTo] the scrubber uses, so it honours the same enabled gate.
     */
    fun skipActiveSegment() {
        val segment = _ui.value.activeSkipSegment ?: return
        val target = skipTargetMs(segment, _ui.value.durationMs) ?: return
        seekTo(target)
    }

    /**
     * Double-tap ripple feedback for the screen (side + seconds, animated by nonce).
     *
     * P2-3 (road to 100/100, audit B-20): double-tap accumulation. A second
     * double-tap on the same side while the pill is still up adds to the
     * seconds it shows (+10s, then +20s, then +30s …) instead of restarting
     * it at +10s — the position already accumulated (each tap seeks), the
     * readout now says so too. There is no triple-tap path to drop: no
     * code ever handled a triple tap specially (grep: no onTripleTap /
     * triple-tap branch anywhere in the player) — a third tap is just
     * another double-tap through detectTapGestures, so it accumulates
     * through this same branch. A tap on the other side, or one after the
     * pill has cleared, replaces the pill. The 900 ms window matches the
     * ripple lifetime PlayerScreen clears on.
     */
    fun showRipple(zone: ScreenZone, deltaMs: Long) {
        _ui.update { current ->
            val previous = current.ripple
            val accumulated = if (previous != null && previous.zone == zone &&
                (previous.deltaMs >= 0) == (deltaMs >= 0) &&
                System.nanoTime() - previous.nonce < RIPPLE_ACCUMULATION_WINDOW_NS
            ) {
                previous.deltaMs + deltaMs
            } else {
                deltaMs
            }
            current.copy(ripple = RippleState(zone, accumulated, System.nanoTime()))
        }
    }

    fun clearRipple() {
        _ui.update { it.copy(ripple = null) }
    }

    /** Frame-step: 1/fps seek (Media3 1.3.1 has no frame API — PLAYER_SPEC §2.3). */
    fun stepFrame(direction: Int) {
        val fps = _ui.value.frameRate?.takeIf { it > 0f } ?: 24f
        val delta = (1000f / fps) * direction.sign
        seekTo(_ui.value.positionMs + delta.toLong())
    }

    /** A-B repeat (§5 P14): set point A at the current playhead. */
    fun setAbPointA() {
        _ui.update { it.copy(abRepeat = abRepeatWithA(it.abRepeat, it.positionMs)) }
    }

    /** A-B repeat (§5 P14): set point B at the current playhead. */
    fun setAbPointB() {
        _ui.update { it.copy(abRepeat = abRepeatWithB(it.abRepeat, it.positionMs)) }
    }

    /** A-B repeat (§5 P14): clear the segment; playback continues normally. */
    fun clearAbRepeat() {
        _ui.update { it.copy(abRepeat = AbRepeat()) }
    }

    fun setSpeed(speed: Float) {
        val c = controller ?: return
        val clamped = speed.coerceIn(0.25f, 4f)
        _ui.update { it.copy(boosting = false) }
        c.playbackParameters = PlaybackParameters(clamped)
        // PL-4 (player polish): a speed pick used to apply with no word —
        // the viewer could not tell whether the tap had landed. The toast
        // names the speed ("1×", never "1.0×").
        // Only caller is the Speed sheet (PlayerSheets.kt), which is always
        // a user pick, so this is never an auto-apply.
        val label = if (clamped == clamped.toInt().toFloat()) "${clamped.toInt()}" else "$clamped"
        viewModelScope.launch { _events.emit(PlayerEvent.Message("Speed: ${label}×")) }
    }

    /** Long-press speed boost (MX): the screen MUST call [endBoost] on release. */
    fun beginBoost(boostSpeed: Float = 2f) {
        val c = controller ?: return
        if (_ui.value.boosting) return
        _ui.update { it.copy(boosting = true) }
        c.playbackParameters = PlaybackParameters(boostSpeed.coerceIn(0.25f, 4f))
    }

    fun endBoost() {
        val c = controller ?: return
        if (!_ui.value.boosting) return
        val restore = _ui.value.speed.coerceIn(0.25f, 4f)
        _ui.update { it.copy(boosting = false) }
        c.playbackParameters = PlaybackParameters(restore)
    }

    /**
     * The user's own volume 0..1, as the right-half gesture sets it. The value handed to
     * the player is this times the persisted boost, clamped into the 0..1 contract by
     * [AudioBoostUi.effectivePlayerGain] — see [applyPlayerVolume].
     */
    fun setUserVolume(volume: Float) {
        val clamped = if (volume.isFinite()) volume.coerceIn(0f, 1f) else 1f
        if (clamped > 0f) lastAudibleVolume = clamped
        _ui.update { it.copy(userVolume = clamped) }
        applyPlayerVolume()
    }

    /** The last audible level, so un-muting restores what the viewer had, not full blast. */
    private var lastAudibleVolume: Float = 1f

    /**
     * Mute / un-mute from the Volume button. Muting keeps the last audible level aside;
     * un-muting restores it. A gesture drag to silence is the same act, so [setUserVolume]
     * is what records the restore point, not this function.
     */
    fun toggleMute() {
        if (_ui.value.userVolume > 0f) setUserVolume(0f)
        else setUserVolume(lastAudibleVolume)
    }

    /** Fullscreen (immersive, system bars hidden) ↔ normal (system bars shown). */
    fun toggleFullscreen() {
        _ui.update { it.copy(fullscreen = !it.fullscreen) }
    }

    // P1-15 (audit B-18): the player no longer writes the audio boost —
    // the 0–200% slider lives in Settings → Audio only, and the player only
    // reads the stored level (collected at line ~484) and applies it in
    // [applyPlayerVolume]. The setter and its debounced save went with the
    // two player sliders that called it.

    /**
     * The one place that writes `Player.setVolume` — and the one place that
     * writes the processor's gain. Three inputs multiply into one requested
     * total: the persisted boost and the user's own volume ([AudioBoostUi.splitGain]);
     * the sleep fade multiplies only the player half. The boost can push the
     * total past 1.0, and the excess is real now: it is the processor's gain,
     * pushed to the store for the service to apply live. The caption comes
     * from [AudioBoostUi.honestSummary] and not from the requested number.
     */
    private fun applyPlayerVolume() {
        val state = _ui.value
        val fade = if (state.sleep.mode == SleepMode.COUNTDOWN) {
            SleepTimer.volumeFactorFor(state.sleep.remainingMs, state.sleep.fadeMs)
        } else {
            1f
        }
        val safeFade = if (fade.isFinite()) fade.coerceIn(0f, 1f) else 1f
        val split = AudioBoostUi.splitGain(state.audioBoostLevel, state.userVolume)
        controller?.volume = split.playerGain * safeFade
        pushAudioEnhancement(split.dspGain)
    }

    /**
     * Pushes the current processor mix to the store: the boost excess from
     * [applyPlayerVolume] (or the caller-supplied [dspGain]) plus the
     * equalizer state. The service collects this and applies it live.
     */
    private fun pushAudioEnhancement(dspGain: Float) {
        store.setAudioEnhancement(AudioEnhancementSettings(dspGain, _ui.value.eqState))
    }

    /** Equalizer on/off, from the EQ sheet. Persisted, applied live. */
    fun setEqEnabled(enabled: Boolean) {
        updateEqState(_ui.value.eqState.copy(enabled = enabled))
    }

    /** One of the named presets, from the EQ sheet. Enables the EQ. */
    fun setEqPreset(presetId: String) {
        val preset = EqPresets.byId(presetId) ?: return
        updateEqState(_ui.value.eqState.withPreset(preset))
    }

    /** One band slider, from the EQ sheet. Moves the state to Custom unless the gains match a preset. */
    fun setEqBandGain(index: Int, gainDb: Float) {
        updateEqState(_ui.value.eqState.withBandGain(index, gainDb))
    }

    private fun updateEqState(next: EqState) {
        _ui.update { it.copy(eqState = next) }
        pushAudioEnhancement(AudioBoostUi.splitGain(_ui.value.audioBoostLevel, _ui.value.userVolume).dspGain)
        // F-03: the EQ band sliders fire per tick — same debounce as the
        // boost level above; the live mix applies immediately in
        // pushAudioEnhancement, only the DataStore write waits.
        scheduleEqStateSave()
    }

    /** Debounced persistence for [updateEqState]; reads the live state at fire time. */
    private var eqStateSaveJob: Job? = null

    private fun scheduleEqStateSave() {
        eqStateSaveJob?.cancel()
        eqStateSaveJob = viewModelScope.launch {
            delay(SYNC_PREFS_SAVE_DEBOUNCE_MS)
            val state = _ui.value.eqState
            settingsRepository.saveEqState(state)
        }
    }

    /** The EQ sheet, opened from the More sheet's Audio row. */
    fun showEqSheet() {
        _ui.update { it.copy(eqSheetVisible = true) }
    }

    fun hideEqSheet() {
        _ui.update { it.copy(eqSheetVisible = false) }
    }

    fun retryCurrentCandidates() {
        // PL-14: a manual Retry takes over from the pending automatic
        // one — the two must never double-fire the same load.
        rateLimitRetryJob?.cancel()
        rateLimitRetryJob = null
        val title = _ui.value.activeRendition?.displayLabel() ?: Brand.name
        store.clearGaveUp()
        // Salaar (2026-11-13): same clock rule as [loadNow] — the retry's
        // clock arms when Media3 holds the retried URL, not at the tap.
        loadRequestedAtMs = SystemClock.elapsedRealtime()
        startAttemptAtMs = null
        startClockPending = true
        playedReportHandle = null // a new attempt may play a handle that already failed
        // Session 155: a retry is a new attempt — the old start error must
        // not ride into this attempt's give-up report.
        store.clearStartError()
        // P-3: same reset as the stage clock — the notice's elapsed line
        // counts from the new request, not the attempt being retried.
        _ui.update { it.copy(deadlineGiveUp = false, startElapsedMs = 0, startRequestElapsedMs = 0) }
        // Screenshot pass 4 (1 Dec 2026): the retry resumes where the
        // viewer stopped, not where the ticker last read — during a
        // stalled resume load the ticker reads 0 and the old code
        // restarted at 0:00 (see switchPositionMs).
        store.requestLoad(title = title, resumePositionMs = switchPositionMs())
    }

    /**
     * Manual failover (§5 P5, the 8 s action): jump to the next print now instead of
     * waiting for the staged failover to exhaust the one being tried. The next print's own
     * runner-ups are staged under it first, and its work scope is carried over, exactly
     * as a quality switch does — so resume points and binge context survive the hop.
     * A no-op when [PlayerUiState.canTryAnotherPrint] is false; the button is never
     * offered then, so this is a guard, not a path the viewer can reach.
     */
    fun tryNextPrint() {
        val handle = _ui.value.nextPrintHandle ?: return
        val active = _ui.value.activeRendition
        val title = _ui.value.pendingTitle ?: active?.displayLabel() ?: Brand.name
        // Screenshot pass 4 (1 Dec 2026): see switchPositionMs — the
        // controller alone reports 0 on a stalled load.
        val positionMs = switchPositionMs()
        val next = _ui.value.bundle?.renditions?.firstOrNull { it.playback.streamId == handle }
        val backups = (next?.playback?.backupStreamIds
            ?: active?.playback?.backupStreamIds.orEmpty())
            .filter { it != handle }
        store.stageFailover(handle, backups)
        store.peekWorkRef(active?.playback?.streamId)?.let { scope ->
            store.stageWorkRef(handle, scope)
            backups.forEach { store.stageWorkRef(it, scope) }
        }
        startStreamHandle(handle, title, startOverrideMs = positionMs.takeIf { it > 1_000 })
    }

    /**
     * Hate-audit H12: manual source switch. The print sheet's rows are
     * tappable now — tapping a rendition loads it now, at the current
     * position, instead of waiting for the staged failover. The same
     * staging as [tryNextPrint]: the new print's runner-ups and the work
     * scope carry over, so resume points and binge context survive the
     * hop. A tap on the print already playing just closes the sheet.
     */
    fun switchRendition(rendition: PlaybackRendition) {
        val active = _ui.value.activeRendition
        // The handle is nullable by design (PlayBundle: a rank can carry
        // no address of ours at all) — a tap on such a rendition loads
        // nothing, so it is a no-op and the sheet stays open for another
        // pick, instead of crashing the compile's non-null contract.
        val handle = rendition.playback.streamId ?: return
        if (handle == active?.playback?.streamId) {
            hidePrintSheet()
            return
        }
        val title = _ui.value.pendingTitle ?: active?.displayLabel() ?: Brand.name
        // Screenshot pass 4 (1 Dec 2026): see switchPositionMs — the
        // controller alone reports 0 on a stalled load.
        val positionMs = switchPositionMs()
        val backups = rendition.playback.backupStreamIds.filter { it != handle }
        store.stageFailover(handle, backups)
        store.peekWorkRef(active?.playback?.streamId)?.let { scope ->
            store.stageWorkRef(handle, scope)
            backups.forEach { store.stageWorkRef(it, scope) }
        }
        hidePrintSheet()
        startStreamHandle(handle, title, startOverrideMs = positionMs.takeIf { it > 1_000 })
    }

    /**
     * The viewer dismissed the 30 s give-up card: keep waiting, with a fresh thirty
     * seconds. A dismiss is not a fix — if the copy is truly dead the card comes back —
     * but a viewer who is still willing to wait should not be nagged every tick.
     */
    fun dismissDeadlineGiveUp() {
        // Salaar (2026-11-13): same clock rule as [loadNow] — the fresh
        // thirty seconds arm when Media3 holds a URL, not at the dismiss.
        loadRequestedAtMs = SystemClock.elapsedRealtime()
        startAttemptAtMs = null
        startClockPending = true
        playedReportHandle = null // a new attempt may play a handle that already failed
        // P-3: same reset as the stage clock — the notice's elapsed line
        // counts from the new request, not the attempt being dismissed.
        _ui.update { it.copy(deadlineGiveUp = false, startElapsedMs = 0, startRequestElapsedMs = 0) }
    }

    /** Manual "next episode" button — same event path as auto-advance at media end. */
    fun requestNextEpisode() {
        // A manual Next while the countdown is running replaces it: the viewer
        // already chose, so the held advance is dropped, never fired twice.
        clearAutoplayCountdown()
        _ui.update { it.copy(endedHasNextEpisode = false) }
        val bundle = store.bundle.value
        val target = bundle?.target
        if (target == null || (target.episode <= 0 && target.season <= 0)) {
            viewModelScope.launch {
                _events.emit(PlayerEvent.Message("No episode context on this link"))
            }
            return
        }
        val season = target.season
        val nextEpisode = (target.episode.coerceAtLeast(1)) + 1
        viewModelScope.launch {
            if (openNextEpisode(season, nextEpisode, target.id.takeIf { it > 0 })) return@launch
            _events.emit(
                PlayerEvent.PlayNextEpisode(
                    workKey = target.workKey,
                    postId = target.id.takeIf { it > 0 },
                    season = season,
                    episode = nextEpisode,
                ),
            )
        }
    }

    /**
     * Whether the END that just happened leads anywhere. A packed file's in-file successor
     * counts, so the advance is never offered before a dead end.
     */
    private fun hasSuccessorAtEnd(state: PlayerUiState): Boolean {
        val bundle = store.bundle.value ?: return false
        return when (
            EpisodeProgression.computeNext(
                bundle = bundle,
                rendition = store.activeRendition(),
                learned = store.learnedOffsets,
                positionMs = state.positionMs,
                durationMs = state.durationMs,
            )
        ) {
            is NextEpisodeAction.InFileSeek,
            is NextEpisodeAction.NextBundleRequest,
            is NextEpisodeAction.CalibrationNeeded,
            -> true
            else -> false
        }
    }

    // ── Smart binge pre-caching ──────────────────────────────────────────────────

    /**
     * Start looking up the next episode's handle while the current one is still playing, so
     * the policy has something to ask for at the threshold instead of discovering at 85% that
     * nobody ever resolved the successor.
     *
     * The episode context comes from the bundle when the server supplied one, and from the
     * scope the detail screen staged otherwise — a route launch carries one opaque handle,
     * so without that stamp there would be no post id to look a successor's ladder up by.
     *
     * Skipped when the next episode lives in THIS file (a packed season whose offset the
     * server or the learned ledger already knows): there is no second address to warm, and
     * the in-file advance the service performs on END is the whole feature there.
     */
    private fun prepareBingePrefetch(bundle: PlaybackBundle) {
        val target = bundle.target
        val rendition = store.activeRendition() ?: bundle.renditions.firstOrNull()
        val scope = store.currentSyncScope()
        val episode = target.episode.takeIf { it > 0 } ?: scope?.episode ?: 0
        val season = target.season.takeIf { it > 0 } ?: scope?.season ?: 0
        val postId = target.id.takeIf { it > 0 } ?: scope?.postId ?: 0
        val isSeries = EpisodeProgression.seriesLikeWorkType(target.workType ?: scope?.workType) ||
            episode > 0
        if (!isSeries || postId <= 0 || episode <= 0 || rendition == null) return
        if (nextEpisodeIsInThisFile(bundle, rendition)) return
        val nextEpisode = episode + 1
        val expectedKey = bingeBundleKey(bundle)
        bingeResolveJob?.cancel()
        bingeResolveJob = viewModelScope.launch {
            val prepared = lookupNextEpisode(postId, season, nextEpisode) ?: return@launch
            // A bundle switch while the lookup ran means this successor belongs to a
            // viewing the viewer already left; never arm it against the new episode.
            if (bingeBundleKey(store.bundle.value) != expectedKey) return@launch
            nextEpisodeHandle = prepared.handle
            preparedNextEpisode = prepared
            publishNextEpisode()
        }
    }

    /** The successor's own ladder, reduced to what a hand-off needs. */
    private suspend fun lookupNextEpisode(postId: Int, season: Int, episode: Int): PreparedNextEpisode? {
        val detail = runCatching { catalogRepository.getPostDetail(postId) }.getOrNull() ?: return null
        val ladder = VipQualityGate.gate(
            QualityLadder.forNumberedScope(
                detail.optionGroups,
                season.takeIf { it > 0 },
                episode,
            ),
            premiumAccess,
            freeQualityCap,
        )
        val option = ladder.resolvedFor(LadderForScope.AUTO) ?: return null
        val handle = option.streamId.takeIf { it.isNotBlank() } ?: return null
        val rungs = ladder.options
            .filter { it.playsHere && it.streamId.isNotBlank() && it.band.isNotBlank() }
            .map {
                LadderRung(
                    band = it.band,
                    streamId = it.streamId,
                    backupHandles = it.backupHandles,
                    label = it.title,
                    // 2-button detail (Nov 2026): the in-player quality
                    // sheet shows the size when the server named one, and
                    // the format in plain words — the binge handoff's
                    // rungs carry them too, or a series episode reached
                    // through "Next" would show neither.
                    sizeBytes = it.sizeBytes,
                    isHls = isHlsOption(it),
                )
            }
        val title = detail.cleanTitle?.takeIf { it.isNotBlank() } ?: detail.title
        return PreparedNextEpisode(
            season = season,
            episode = episode,
            handle = handle,
            title = title,
            backupHandles = option.backupHandles,
            rungs = rungs,
            startBand = option.band,
            auto = ladder.autoBand != null && option.band == ladder.autoBand,
            posterUrl = detail.posterUrl,
            year = detail.year,
            castNames = parseCastNames(detail.castNames),
        )
    }

    /** True when the successor's start position in this same file is already known. */
    private fun nextEpisodeIsInThisFile(bundle: PlaybackBundle, rendition: PlaybackRendition): Boolean {
        val coverage = rendition.coverage
        if (!coverage.isPacked()) return false
        val target = bundle.target
        val next = target.episode.coerceAtLeast(1) + 1
        val season = coverage.season.takeIf { it > 0 } ?: target.season
        val known = coverage.episodes.any { it.number == next } ||
            store.learnedOffsets.lookup(target.workKey, season, next, rendition.print.label) != null
        // A pack that simply runs on (no chapter row) still needs no second address, so it
        // counts as in-file: the service seeks at END and there is nothing to pre-fetch.
        return known || coverage.lastEpisode == 0 || next <= coverage.lastEpisode
    }

    /**
     * One binge tick: ask the policy, and act on a real request exactly once.
     *
     * Session 123: the act used to be only a probe — the redirector was asked
     * about the handle and the successor marked resolved, but zero bytes were
     * fetched, so the advance still waited on the first bytes. The head-pull
     * entry point the old comment said did not exist is the engine's own
     * `seedPreview` (the same bounded ahead-window the player seeds while
     * watching), so the tick now pulls the next episode's head through it
     * after a usable probe. The budget (`mayPreview`) and the Wi-Fi-only
     * switch still apply: on mobile data with Wi-Fi-only on, the link stays
     * warm and the bytes wait for Wi-Fi.
     */
    private fun tickBingePreload(positionMs: Long, durationMs: Long) {
        val bundle = store.bundle.value ?: return
        val target = bundle.target
        val episode = target.episode.takeIf { it > 0 } ?: store.currentSyncScope()?.episode ?: 0
        val isSeries = EpisodeProgression.seriesLikeWorkType(target.workType) || episode > 0
        val decision = bingePlanner.tick(positionMs, durationMs, isSeries, nextEpisodeHandle)
        if (decision is BingePreloadDecision.PrefetchNextHead) prefetchNextEpisodeHead(decision.handle)
    }

    /**
     * Ask the redirector about one handle and report what the answer *was*, as primitives —
     * same reasoning as `CatalogRepository.probePost`: the refusal/silence distinction is what
     * decides whether a viewer's saved row gets hidden, and a `runCatching` that flattens a 404
     * and a dead socket into `null` is exactly the bug that rule exists to avoid.
     */
    private suspend fun probeHandle(handle: String): HandleProbe = try {
        HandleProbe(catalogRepository.resolveStream(handle), null, null, noAnswer = false)
    } catch (e: HttpException) {
        HandleProbe(null, e.code(), null, noAnswer = false)
    } catch (e: Exception) {
        HandleProbe(null, null, null, noAnswer = true)
    }

    private fun prefetchNextEpisodeHead(handle: String) {
        bingePrefetchJob?.cancel()
        bingePrefetchJob = viewModelScope.launch {
            val probe = probeHandle(handle)
            // A redirector that refuses this handle by name is not a hiccup: the successor is
            // gone, and a saved row pointing at it must stop looking playable. Silence, by
            // contrast, says nothing and is left as one.
            if (probe.answer == AdultPolicy.ServerAnswer.GONE) {
                store.currentSyncScope()?.postId
                    // 0 is the scope's "no post" default, never a row to mark.
                    ?.takeIf { it > 0 }
                    ?.let { savedId -> favoritesRepository.recordStreamRefusal(savedId) }
                _events.emit(PlayerEvent.Message(NEXT_UNAVAILABLE))
                return@launch
            }
            val answer = probe.response
            // `streamId` is the model's own "this answer is usable" test: a successful lookup
            // that produced no handle of ours is a false success and says nothing to the user.
            if (answer?.streamId == null) return@launch
            val prepared = preparedNextEpisode
            if (prepared != null && prepared.handle == handle) {
                preparedNextEpisode = prepared.copy(resolved = true)
            }
            // Session 123: the probe alone never fetched a byte. Pull the next
            // episode's head through the engine's preview pass now — the same
            // bounded ahead-window the player seeds while watching — so the
            // advance starts on bytes already on disk. The engine's own budget
            // (`mayPreview`) decides whether the bytes are affordable, and the
            // Wi-Fi-only switch decides whether mobile data may buy them: with
            // Wi-Fi-only on and no Wi-Fi, the link stays warm and the bytes
            // wait. A preview that fails is silent — the advance still works,
            // it just waits on the first bytes again.
            val engine = CacheEngineHolder.engine
            val onWifi = connectivityProbe.current() == NetworkClass.WIFI
            if (engine != null && !DataSaver.wifiOnlyBlocks(wifiOnlyDownloads, onWifi)) {
                val url = withVipPass(
                    streamRedirectUrl(apiProvider.currentBaseUrl(), handle),
                    // Session 123: the preview fetches bytes through the same
                    // redirector the player uses, so the same pass rides it —
                    // a VIP next episode prefetches instead of 402ing.
                    syncAccountRepository.currentVipPass(),
                )
                val label = prepared
                    ?.takeIf { it.handle == handle }
                    ?.let { "Episode ${it.episode}" }
                    ?: "Next episode"
                runCatching {
                    engine.seedPreview(
                        PreviewRequest(
                            key = CacheSessionKey(renditionKey = handle, url = url),
                            url = url,
                            expectedTotalBytes = answer.fileSizeBytes?.takeIf { it > 0L },
                            resumable = answer.resumable ?: false,
                            printLabel = label,
                            // DL-4 (7 Dec 2026): the successor's title rides
                            // along — the prepared title when this probe is
                            // for the prepared episode, else the title now
                            // playing. The seed used to carry no title, so
                            // its row read "Untitled download".
                            title = prepared
                                ?.takeIf { it.handle == handle }
                                ?.title?.takeIf { it.isNotBlank() }
                                ?: _ui.value.pendingTitle?.takeIf { it.isNotBlank() }
                                .orEmpty(),
                        ),
                    )
                }
            }
            _events.emit(
                PlayerEvent.Message("Next episode ready — its link is live, so advancing will not wait on a lookup"),
            )
        }
    }

    /**
     * Open the successor requested by the END signal or the manual next button.
     *
     * [preparedNextEpisode] is the fast path: the ladder was already resolved and the
     * redirector was already asked at 85%, so this is an install and a load. When nothing
     * was prepared (a very short episode, a seek past the threshold, a just-opened link)
     * the ladder is looked up now, which is still the same hand-off minus the warming.
     * False means no playable rung exists, and the caller falls back to the app's event
     * route rather than pretending the episode advanced.
     */
    private suspend fun openNextEpisode(season: Int, episode: Int, postId: Int?): Boolean {
        val prepared = preparedNextEpisode
            ?.takeIf { it.season == season && it.episode == episode }
            ?: lookupNextEpisode(
                postId = postId?.takeIf { it > 0 } ?: store.currentSyncScope()?.postId ?: return false,
                season = season,
                episode = episode,
            )
            ?: return false
        openPrepared(prepared)
        return true
    }

    private fun openPrepared(prepared: PreparedNextEpisode) {
        // Carry the work's scope onto every address of the successor, exactly as the detail
        // screen does when it launches a rung: a resume point belongs to the episode, not to
        // whichever handle happens to serve it.
        store.currentSyncScope()?.let { current ->
            val scope = current.copy(season = prepared.season, episode = prepared.episode)
            (listOf(prepared.handle) + prepared.backupHandles +
                prepared.rungs.flatMap { listOf(it.streamId) + it.backupHandles })
                .distinct()
                .forEach { store.stageWorkRef(it, scope) }
        }
        // D-35: carry the successor's display metadata with its scope, so the loading
        // state of the next episode shows its poster instead of a black void.
        val nextMeta = PlayerSessionStore.TitleMeta(
            posterUrl = prepared.posterUrl,
            year = prepared.year,
            castNames = prepared.castNames,
        )
        (listOf(prepared.handle) + prepared.backupHandles +
            prepared.rungs.flatMap { listOf(it.streamId) + it.backupHandles })
            .distinct()
            .forEach { store.stageTitleMeta(it, nextMeta) }
        store.stageFailover(prepared.handle, prepared.backupHandles)
        if (prepared.rungs.isNotEmpty()) {
            store.stageAutoLadder(prepared.handle, prepared.rungs, prepared.startBand, prepared.auto)
        }
        preparedNextEpisode = null
        nextEpisodeHandle = null
        publishNextEpisode()
        startStreamHandle(prepared.handle, prepared.title)
    }

    private fun bingeBundleKey(bundle: PlaybackBundle?): String? = bundle?.let {
        "${it.session.id}-${it.target.workKey}-${it.target.season}-${it.target.episode}-${it.target.id}"
    }

    // ── Sheet visibility ─────────────────────────────────────────────────────────

    /**
     * PL-2 (7 Dec 2026): the Speed, Sleep, Tracks and Subtitle sheets
     * pause playback while open — a viewer reading a sheet is not
     * watching, and the picture should not run on without them. The
     * pause is remembered in [sheetPausedPlayback] so the close resumes
     * only what the sheet stopped (see [togglePlayPause], which takes
     * over when the viewer pauses or plays by hand while a sheet is open).
     */
    private fun pauseForSheet() {
        val c = controller ?: return
        if (c.isPlaying) {
            rememberResume()
            c.pause()
            sheetPausedPlayback = true
        }
    }

    /** PL-2: resume only when a sheet caused the pause and no sheet is still open. */
    private fun resumeAfterSheet() {
        val state = _ui.value
        if (!sheetPausedPlayback) return
        if (state.speedSheetVisible || state.sleepSheetVisible || state.tracksSheetVisible ||
            state.subtitleSheetVisible || state.subtitleOffsetSheetVisible
        ) return
        sheetPausedPlayback = false
        controller?.takeIf { !it.isPlaying }?.play()
    }

    fun showSpeedSheet() {
        pauseForSheet()
        _ui.update { it.copy(speedSheetVisible = true) }
    }

    fun hideSpeedSheet() {
        _ui.update { it.copy(speedSheetVisible = false) }
        resumeAfterSheet()
    }

    fun showTracksSheet() {
        pauseForSheet()
        _ui.update { it.copy(tracksSheetVisible = true) }
    }

    fun hideTracksSheet() {
        _ui.update { it.copy(tracksSheetVisible = false) }
        resumeAfterSheet()
    }

    fun showSubtitleSheet() {
        pauseForSheet()
        _ui.update { it.copy(subtitleSheetVisible = true) }
    }

    fun hideSubtitleSheet() {
        _ui.update { it.copy(subtitleSheetVisible = false) }
        resumeAfterSheet()
    }

    /** Opens the sync sheet alone: the subtitle list and the offset control never stack. */
    fun showSubtitleOffsetSheet() {
        _ui.update { it.copy(subtitleSheetVisible = false, subtitleOffsetSheetVisible = true) }
    }

    fun hideSubtitleOffsetSheet() {
        _ui.update { it.copy(subtitleOffsetSheetVisible = false) }
        // PL-2: the offset sheet shares the subtitle sheet's pause — a
        // close here is the last sheet closing, so playback resumes.
        resumeAfterSheet()
    }

    /**
     * Live subtitle sync. Called on every slider frame and on each quick button, so the
     * custom SRT/VTT overlay re-renders on the next frame AND the service's decoder wrapper
     * retimes the native track from the same number while playback continues.
     *
     * A positive value shows the text later, matching both render paths. The value is
     * remembered for this title (see [scheduleSyncPrefsSave]) — the sheet is where a
     * per-file correction is made, so the next episode of the same work opens with it.
     */
    fun setSubtitleOffset(delayMs: Long) {
        val clamped = SubtitleOffset.clamp(delayMs)
        _ui.update { it.copy(subtitle = it.subtitle.copy(delayMs = clamped)) }
        store.subtitleOffsetMs = clamped
        scheduleSyncPrefsSave()
    }

    /**
     * Live audio sync. Called on every slider frame and on each quick button; the delay
     * processor in the service's audio sink retimes the sound from the same number while
     * playback continues, with no rebuild and no seek.
     *
     * A positive value plays the sound later, matching the subtitle convention. The
     * value is remembered for this title (see [scheduleSyncPrefsSave]).
     */
    fun setAudioDelay(delayMs: Long) {
        val clamped = AudioOffset.clamp(delayMs)
        _ui.update { it.copy(audioDelayMs = clamped) }
        store.setAudioDelayMs(clamped)
        scheduleSyncPrefsSave()
    }

    /**
     * REA #3: the sync offsets for the work now playing, loaded once per title and
     * applied to the UI, the subtitle paths and the audio sink. A work with no saved
     * row opens in sync (both offsets 0) — the correction belongs to the file that
     * needed it, never to the next title. Called from the bundle collector, which
     * is where a new episode's identity first lands.
     */
    private var lastSyncPrefsWorkRef: String? = null
    private var syncPrefsSaveJob: Job? = null

    private fun applySavedSyncPrefs(workRef: String?) {
        if (workRef == lastSyncPrefsWorkRef) return
        lastSyncPrefsWorkRef = workRef
        syncPrefsSaveJob?.cancel()
        if (workRef.isNullOrBlank()) {
            applySyncOffsets(audioDelayMs = 0L, subtitleDelayMs = 0L)
            return
        }
        viewModelScope.launch {
            val saved = runCatching { titleSyncPrefsDao.findByWorkRef(workRef) }.getOrNull()
            applySyncOffsets(
                audioDelayMs = saved?.audioDelayMs ?: 0L,
                subtitleDelayMs = saved?.subtitleDelayMs ?: 0L,
            )
        }
    }

    /** One place that puts both offsets into the UI and the two live paths. */
    private fun applySyncOffsets(audioDelayMs: Long, subtitleDelayMs: Long) {
        val audio = AudioOffset.clamp(audioDelayMs)
        val subtitle = SubtitleOffset.clamp(subtitleDelayMs)
        _ui.update { it.copy(audioDelayMs = audio, subtitle = it.subtitle.copy(delayMs = subtitle)) }
        store.setAudioDelayMs(audio)
        store.subtitleOffsetMs = subtitle
    }

    /**
     * Persists the live offsets for the work now playing, debounced so a slider drag
     * writes once instead of once per frame. A row with both offsets 0 is deleted —
     * "in sync" and "never asked" are the same absence, exactly like a cleared thumb.
     * A Room write never touches playback: a failure here is swallowed, because a
     * viewer mid-scene must never lose their picture to a preference save.
     */
    private fun scheduleSyncPrefsSave() {
        syncPrefsSaveJob?.cancel()
        syncPrefsSaveJob = viewModelScope.launch {
            delay(SYNC_PREFS_SAVE_DEBOUNCE_MS)
            val workRef = lastSyncPrefsWorkRef?.takeIf { it.isNotBlank() } ?: return@launch
            val audio = _ui.value.audioDelayMs
            val subtitle = _ui.value.subtitle.delayMs
            runCatching {
                if (audio == 0L && subtitle == 0L) {
                    titleSyncPrefsDao.deleteByWorkRef(workRef)
                } else {
                    titleSyncPrefsDao.insert(
                        TitleSyncPrefs(
                            workRef = workRef,
                            audioDelayMs = audio,
                            subtitleDelayMs = subtitle,
                        ),
                    )
                }
            }
        }
    }

    fun showPrintSheet() {
        _ui.update { it.copy(printSheetVisible = true) }
    }

    fun hidePrintSheet() {
        _ui.update { it.copy(printSheetVisible = false) }
    }

    fun showMoreSheet() {
        _ui.update { it.copy(moreSheetVisible = true) }
    }

    fun hideMoreSheet() {
        _ui.update { it.copy(moreSheetVisible = false) }
    }

    fun showSleepSheet() {
        pauseForSheet()
        _ui.update { it.copy(sleepSheetVisible = true) }
    }

    fun hideSleepSheet() {
        _ui.update { it.copy(sleepSheetVisible = false) }
        resumeAfterSheet()
    }

    fun showPlayFromDialog() {
        _ui.update { it.copy(playFromDialogVisible = true) }
    }

    fun hidePlayFromDialog() {
        _ui.update { it.copy(playFromDialogVisible = false) }
    }

    // ── Aspect / rotation / lock / audio-only ────────────────────────────────────

    fun cycleAspect() {
        // P10 (round 2): leaving an aspect resets the zoom pan — a pan
        // from ZOOM must not survive into FIT, where it would offset a
        // picture that fills the frame.
        _ui.update { it.copy(aspect = AspectMode.nextOf(it.aspect), videoPan = Offset.Zero) }
    }

    fun setAspect(mode: AspectMode) {
        _ui.update { it.copy(aspect = mode, videoPan = Offset.Zero) }
    }

    /**
     * PL-4 (player polish): the pinch zoom path — the same mode change as
     * [setAspect], but it says so. A pinch is easy to do by accident, and
     * the old path flipped FIT ↔ ZOOM with zero on-screen acknowledgment,
     * leaving the viewer with a cropped picture and no hint how to undo
     * it. The toast names the undo ("tap Fit to reset") on the way in and
     * confirms the reset on the way out. The zoom chip and the More sheet
     * keep calling [setAspect] — they are visible controls, not gestures,
     * so they need no toast.
     */
    fun setAspectFromPinch(mode: AspectMode) {
        _ui.update { it.copy(aspect = mode, videoPan = Offset.Zero) }
        val message = if (mode == AspectMode.ZOOM) {
            "Zoomed in — tap Fit to reset"
        } else {
            "Fit to screen"
        }
        viewModelScope.launch { _events.emit(PlayerEvent.Message(message)) }
    }

    /**
     * PL-3 (player polish): the Skip pill's X — a refusal, not a seek.
     * The pill stays down while this window is still the active one (the
     * ticker clears the dismissal when a different window, or none, is
     * active, so the next episode's intro still offers its skip).
     */
    fun dismissSkipSegment() {
        _ui.update { state ->
            state.copy(dismissedSkipSegment = state.activeSkipSegment)
        }
    }

    /**
     * PL-3 (player polish): the Next-episode pill's X — a refusal, not an
     * advance. The dismissal clears when the last-30s window closes (see
     * the ticker), so seeking back into the window offers it again.
     */
    fun dismissNextEpisodePill() {
        _ui.update { it.copy(nextEpisodePillDismissed = true) }
    }

    /**
     * P10 (round 2): the two-finger pan while zoomed — a fraction of the
     * surface, clamped to ±0.25 so the picture can be dragged but never
     * lost off-screen. Leaving ZOOM resets it (see [setAspect]).
     */
    fun setVideoPan(pan: Offset) {
        _ui.update { it.copy(videoPan = clampVideoPan(pan)) }
    }

    fun toggleOrientation() {
        _ui.update { it.copy(orientation = it.orientation.toggled()) }
    }

    /**
     * H18 (user decision 04:42 PKT 20 Nov): set the orientation to the
     * phone's held orientation at player entry, so the entry effect's
     * sensor request is not overwritten by the stale LANDSCAPE default.
     */
    fun setOrientation(orientation: PlayerOrientation) {
        _ui.update { it.copy(orientation = orientation) }
    }

    /**
     * REA #4 (Netflix, Nov 2026): the "Play Something" shuffle for the
     * give-up card — a weighted random pick from the "For you" pool
     * ([ForYouPoolStore]), so a title that will not play still ends in
     * something playing. [canPlaySomething] is false when the ranker has
     * no row (yet), so the card never offers a shuffle with nothing
     * behind it; the pick itself is taken at tap time, never at
     * composition, so two taps draw two titles.
     */
    val canPlaySomething: Boolean get() = ForYouPoolStore.hasPicks()

    fun playSomething(): Post? = ForYouPoolStore.pick()

    fun setLocked(locked: Boolean) {
        // MX #7 — Kids Lock: unlocking in kids mode asks for the PIN first.
        // The screen raises the pad on the event this emits, and the PIN's
        // success calls [unlockWithKidsPin] instead of coming back here —
        // so a kid hammering the unlock button only ever gets the pad.
        // Locking always works: a kid may lock, never unlock.
        if (!locked && kidsMode && !kidsUnlockGranted) {
            viewModelScope.launch { _events.emit(PlayerEvent.RequestKidsPin) }
            return
        }
        _ui.update { it.copy(locked = locked) }
        // MX #9 — the lock is a Cast input: locking takes the button away
        // and ends a live session (the service enforces the store's
        // answer); unlocking offers it again.
        recomputeCastAllowed()
    }

    /**
     * MX #7 — Kids Lock: the PIN's success path — unlocks the player and
     * records the grant for this title only. A new episode re-locks (the
     * bundle collector below), and turning the mode off clears the grant.
     */
    fun unlockWithKidsPin() {
        kidsUnlockGranted = true
        _ui.update { it.copy(locked = false) }
        // MX #9 — the PIN's success offers Cast again (see setLocked).
        recomputeCastAllowed()
    }

    /**
     * Full chrome ↔ Ghost mode. Persisted through the same DataStore the settings screen
     * writes, so the next episode opens in the frame the viewer last asked for, and so the
     * two entry points (this button and the settings row) can never disagree.
     *
     * The operator's `pure_cinema` switch is the one thing that can refuse this: the screen
     * already hides both buttons while it is off, and this guard is what stops any other caller
     * from smuggling chrome away behind that switch. The stored choice is not rewritten, so the
     * viewer gets the mode back the moment the board allows it again.
     */
    fun toggleViewMode() {
        val to = ViewMode.nextOf(_ui.value.viewMode)
        if (to == ViewMode.PURE_CINEMA && !_ui.value.pureCinemaAllowed) return
        _ui.update { it.copy(viewMode = to) }
        viewModelScope.launch { settingsRepository.saveViewModeChoice(to.name) }
    }

    fun toggleAudioOnly() {
        val c = controller ?: return
        val to = !_ui.value.audioOnly
        // Background/audio-only playback: video renderer off, audio keeps running via session.
        c.trackSelectionParameters = c.trackSelectionParameters.buildUpon()
            .setTrackTypeDisabled(C.TRACK_TYPE_VIDEO, to)
            .build()
        _ui.update { it.copy(audioOnly = to) }
    }

    /**
     * MX "downmix to stereo" analogue: 1.3.1 cannot downmix, but can restrict SELECTION to
     * stereo tracks (setMaxAudioChannelCount verified). Documented in PLAYER_SPEC §2.3.
     */
    fun toggleStereoOnly() {
        val c = controller ?: return
        val to = !_ui.value.stereoOnly
        c.trackSelectionParameters = c.trackSelectionParameters.buildUpon()
            .setMaxAudioChannelCount(if (to) 2 else Integer.MAX_VALUE)
            .build()
        _ui.update { it.copy(stereoOnly = to) }
    }

    // ── Tracks: audio & subtitle selection ───────────────────────────────────────

    /**
     * PL-4 (player polish): the Audio sheet's pick. [announce] is true only
     * from the sheet, so a viewer pick says its name out loud ("Audio:
     * Hindi") while the load-time auto-apply ([applyPreferredAudioTrack])
     * stays silent. [cycleAudioTrack] keeps its own toast and passes the
     * default, so it never announces twice.
     */
    fun selectAudioTrack(option: TrackUiOption?, persist: Boolean = true, announce: Boolean = false) =
        selectTrack(C.TRACK_TYPE_AUDIO, option, persist, announce)

    /**
     * PL-4 (player polish): the Subtitles sheet's pick — same announce
     * discipline as [selectAudioTrack]; a sheet pick says "Subtitles:
     * English" (or "Subtitles off") while the load-time honoring
     * ([applyPreferredSubtitleTrack]) stays silent. null → subtitles off.
     *
     * G7: an explicit pick (persist = true — the sheet, never the
     * load-time policy re-application) also retires the overlay file: one
     * subtitle at a time, so a native pick never renders on top of a
     * bundle/SAF subtitle. The policy path (persist = false) never clears
     * — it runs before the overlay loads, and a failover re-report must
     * not silence a bundle subtitle the viewer hand-picked.
     */
    fun selectSubtitleTrack(option: TrackUiOption?, persist: Boolean = true, announce: Boolean = false) {
        if (persist) {
            customSubtitleFile = null
            customSubtitleFromBundle = false
            _ui.update { it.copy(customSubtitleLoaded = null) }
        }
        selectTrack(C.TRACK_TYPE_TEXT, option, persist, announce)
    }

    /**
     * PL-15 (7 Dec 2026): the language of the viewer's latest hand pick
     * (sheet row, cycle, or the Settings row), set synchronously in
     * [selectTrack] and cleared only when the settings flow has caught
     * up with it. The settings write is async, and
     * [applyPreferredAudioTrack] runs on every tracks report — without
     * this guard it re-applies the STALE stored preference (Hindi) over
     * the pick (English) before the save lands, and the revert then
     * saves Hindi back over the pick, making it permanent. A manual
     * pick is the effective preference from the tap, not from the save.
     */
    private var manualAudioLanguage: String? = null

    /**
     * A1 (9 Dec 2026): the band the viewer picked by hand — the pin
     * [applyManualVideoConstraint] re-asserts on every tracks report.
     * Null while Auto owns the choice (or the title has no ladder): no
     * pin, Media3 adapts freely inside the manifest. Set in
     * [selectQualityBand] and [armQualityChoices], cleared on a new bundle
     * and for a local file — a pin from one title never leaks into the next.
     */
    private var manualVideoBand: String? = null

    /**
     * A1: write a (maxWidth, maxHeight) cap into the controller's track
     * selection parameters, or clear it (null). The write is skipped when
     * the controller already carries exactly this cap, so the tracks
     * report's re-application is a no-op instead of a re-selection.
     * `buildUpon` preserves everything else on the parameters — the audio
     * override, the audio-only toggle, the stereo cap — so the pin never
     * fights those, and they never clear it.
     */
    private fun applyVideoSizeConstraint(size: Pair<Int, Int>?) {
        val c = controller ?: return
        val params = c.trackSelectionParameters
        val wantWidth = size?.first ?: Format.NO_VALUE
        val wantHeight = size?.second ?: Format.NO_VALUE
        if (params.maxVideoWidth == wantWidth && params.maxVideoHeight == wantHeight) return
        c.trackSelectionParameters = params.buildUpon()
            .setMaxVideoSize(wantWidth, wantHeight)
            .build()
    }

    /**
     * A1: re-assert the manual band's pin from [manualVideoBand]. The
     * controller's parameters are player-level, so a failover hop's
     * setMediaItem keeps them — but a player rebuild (decoder-mode
     * change) resets them, so this runs on every tracks report, the same
     * re-application path as [applyPreferredAudioTrack]. No-op when Auto
     * owns the choice: a null band clears any stale pin.
     */
    private fun applyManualVideoConstraint() {
        applyVideoSizeConstraint(maxVideoSizeForBand(manualVideoBand))
    }

    /**
     * Apply the user's audio language to the tracks the player just reported.
     *
     * [AudioTrackPolicy.pickPreferred] returns null in the two cases where forcing a
     * selection would make things worse — the stream has nothing in that language, and the
     * language is already playing — so a null answer is honoured as "change nothing" rather
     * than second-guessed here. Media3's own locale heuristic is left in charge exactly when
     * neither the viewer nor their region expressed a preference (East Asian audio); a
     * viewer who never chose still gets their region's default, Hindi for Desi.
     *
     * PL-15: the preference applied here is the manual pick when one is
     * pending ([manualAudioLanguage]), and the application never writes
     * back to Settings — a policy re-application is not a choice, so it
     * must not overwrite the stored preference (that is what baked the
     * revert into the next episode).
     */
    private fun applyPreferredAudioTrack() {
        val state = _ui.value
        // B2 (player-universality): hand the standing preference to
        // Media3 itself, so a rebuilt item starts on the right track
        // without waiting for the tracks report. The manual pick stays
        // an override, not a standing preference — only the stored /
        // region value is written here — and the write runs before the
        // early returns below, so "Player default" (or no preference)
        // clears a stale selector value instead of leaving it set.
        applyPreferredAudioLanguageToSelector(state.preferredAudioLanguage)
        val preferred = (manualAudioLanguage ?: state.preferredAudioLanguage)
            ?.takeIf { it.isNotBlank() } ?: return
        if (controller == null) return
        val picked = AudioTrackPolicy.pickPreferred(
            state.audioTrackRows(),
            preferred,
            state.preferredAudioFallback,
        ) ?: return
        if (picked == state.selectedAudioId) return
        val option = state.audioTracks.firstOrNull { it.id == picked } ?: return
        selectAudioTrack(option, persist = false)
    }

    /**
     * B2: the one write of the standing audio-language preference into
     * the controller's track-selection parameters. Skipped when the
     * selector already holds the tag, so a tracks report never
     * re-selects for nothing — and the live parameters are read, not a
     * cached value, so the write re-arms itself when the service
     * rebuilds its player underneath (the rebuilt player starts with
     * the default parameters, and the next tracks report re-applies).
     * Media3 holds the preference as a language LIST
     * ([TrackSelectionParameters.preferredAudioLanguages] — no singular
     * getter exists), so a null tag is an empty list and a tag is a
     * one-element list; the setter stays the singular
     * `setPreferredAudioLanguage`. The override a manual pick installed
     * is untouched: the builder copies it, and an override outranks a
     * preference on the item it was set for.
     */
    private fun applyPreferredAudioLanguageToSelector(preference: String?) {
        val c = controller ?: return
        val tag = AudioTrackPolicy.preferredAudioLanguageTag(preference)
        if (c.trackSelectionParameters.preferredAudioLanguages == listOfNotNull(tag)) return
        c.trackSelectionParameters = c.trackSelectionParameters.buildUpon()
            .setPreferredAudioLanguage(tag)
            .build()
    }

    /**
     * The (playback, preference) pair the subtitle row has already honoured.
     *
     * WHY TEXT NEEDS A GATE AUDIO DOES NOT: audio can only ever be asked to select a track or
     * to say nothing, and a hand-picked track simply re-reports itself. The subtitle row also
     * says "turn off", and `onTracksChanged` fires after every selection made from the
     * Subtitles sheet — re-running an Off on that report would silence what the viewer just
     * chose, mid-episode. The pair is keyed on the binge lifecycle rather than the media item,
     * for the same reason the planner is: a silent failover or an Auto move is a new address
     * for the same viewing, and dropping the subtitles under either would be a second bug.
     * A new file, a new episode, or a new preference value changes the pair and re-arms it.
     */
    private var subtitleHonouredFor: Pair<String, String?>? = null

    /**
     * The (playback, preference) pair the bundle's own custom subtitle
     * already honoured — the same fire-once discipline as
     * [subtitleHonouredFor], on its own gate, so loading the overlay file
     * never spends the native row's gate and a sheet selection never
     * re-fetches under the viewer.
     */
    private var bundleCustomSubtitleHonouredFor: Pair<String, String?>? = null

    /**
     * Apply the Settings subtitle language to the text tracks the player just reported.
     *
     * [SubtitleTrackPolicy.decide] makes the three-way call and goes through the same
     * matcher the audio row uses, so a preference typed as "Hindi" finds a track tagged "hi"
     * here exactly as it does for audio, and an unmatched preference leaves the player's own
     * default alone instead of guessing. Off is the same act as the sheet's "Turn subtitles
     * off": it disables the text renderer, which also quietens a native external file.
     */
    private fun applyPreferredSubtitleTrack() {
        val c = controller ?: return
        val state = _ui.value
        // D4 (player universality): the stored subtitle language never reached Media3 —
        // no setPreferredTextLanguage anywhere — so native tracks started on the
        // device-locale default until the policy below corrected them after the tracks
        // reported. The same stored spelling the policy reads is converted to a BCP-47
        // tag and written into the controller here, before the empty-tracks return, so
        // the preference is in force for the next item too, not only for a file that
        // happens to carry text tracks. The write is change-gated: rebuilding the
        // parameters re-runs selection, so an unchanged tag must not be rewritten on
        // every tracks report. A null tag (Off / Player default / never set) clears a
        // tag an earlier preference wrote.
        val textLanguage = AudioTrackMatcher.preferredTextLanguageTag(state.preferredSubtitleLanguage)
        if (c.trackSelectionParameters.preferredTextLanguages != listOfNotNull(textLanguage)) {
            c.trackSelectionParameters = c.trackSelectionParameters.buildUpon()
                .setPreferredTextLanguage(textLanguage)
                .build()
        }
        // Before the gate: a file with no text tracks has nothing to pick and nothing to
        // silence, and it must not spend the pair a file that has tracks will need.
        if (state.subtitleTracks.isEmpty()) return
        val key = bingeBundleKey(store.bundle.value).orEmpty() to state.preferredSubtitleLanguage
        if (key == subtitleHonouredFor) return
        subtitleHonouredFor = key
        when (val decision = SubtitleTrackPolicy.decide(state.subtitleTrackRows(), state.preferredSubtitleLanguage)) {
            SubtitleTrackDecision.TurnOff -> selectSubtitleTrack(null, persist = false)
            SubtitleTrackDecision.LeaveAlone -> Unit
            is SubtitleTrackDecision.Select -> {
                val option = state.subtitleTracks.firstOrNull { it.id == decision.id } ?: return
                selectSubtitleTrack(option, persist = false)
            }
        }
    }

    /**
     * Load the bundle's own custom-rendered (SRT/VTT) subtitle tracks into
     * the overlay (Gap A3 / G7). Native tracks reach the Media3 picker
     * through the factory; SRT/VTT are filtered out there by design — the
     * overlay renders them — so without this the bundle's most common
     * subtitle format would arrive and then never display.
     *
     * G7: ALL of the bundle's overlay tracks are published as picker rows
     * ([bundleSubtitleOptions]) — the viewer switches languages from the
     * Captions menu ([selectBundleSubtitle]), and a switch is an overlay
     * file swap, never a media-item rebuild. The auto-pick below only
     * chooses the FIRST language: it follows the same policy as the
     * native row ([SubtitleTrackPolicy.decide]) — the viewer's language,
     * and nothing when it matches none — never a guess, and Off loads
     * nothing. Fire-once per bundle + preference on its own gate, so a
     * failover hop or a sheet selection never re-fetches under the viewer.
     * A new bundle retires the previous bundle's file and its cache; a
     * viewer-picked SAF file is theirs and stays.
     */
    private fun applyBundleCustomSubtitle() {
        val bundle = store.bundle.value ?: return
        val rendition = store.activeRendition() ?: bundle.renditions.firstOrNull() ?: return
        // Publish every language first, before the fire-once gate: the
        // rows are what the sheet lists, and a hop that re-reports tracks
        // must not un-publish them by returning early below.
        val options = bundleSubtitleOptions(rendition.tracks)
        _ui.update { it.copy(bundleSubtitleTracks = options) }
        val state = _ui.value
        val key = bingeBundleKey(bundle).orEmpty() to state.preferredSubtitleLanguage
        if (key == bundleCustomSubtitleHonouredFor) return
        bundleCustomSubtitleHonouredFor = key
        if (customSubtitleFromBundle) {
            customSubtitleFile = null
            customSubtitleFromBundle = false
            bundleSubtitleFiles.clear()
            // The checkmark belongs to the old bundle's rows: bundle ids
            // repeat per bundle ("bundle-sub-0"), so a stale one would
            // checkmark a row of the new bundle that never loaded.
            _ui.update { state ->
                state.copy(
                    customSubtitleLoaded = null,
                    selectedSubtitleId = state.selectedSubtitleId
                        ?.takeUnless { it.startsWith("bundle-sub-") },
                )
            }
        }
        if (options.isEmpty()) return
        // One subtitle at a time: when the preferred language already has
        // a native track, the native row owns it and the overlay does not
        // also load one — decided from the same policy over the same rows
        // the native apply just ran, not from a selected id that could be
        // stale from the previous bundle. The viewer can still switch to
        // any bundle language from the sheet.
        val nativeDecision = SubtitleTrackPolicy.decide(state.subtitleTrackRows(), state.preferredSubtitleLanguage)
        if (nativeDecision is SubtitleTrackDecision.Select) return
        val rows = options.map { option ->
            AudioTrackRow(
                id = option.id,
                language = option.language,
                label = option.label,
                selected = false,
                supported = true,
            )
        }
        val picked = when (val decision = SubtitleTrackPolicy.decide(rows, state.preferredSubtitleLanguage)) {
            is SubtitleTrackDecision.Select -> options.firstOrNull { it.id == decision.id }
            else -> null
        } ?: return
        viewModelScope.launch {
            val file = bundleSubtitleFiles.fileFor(picked) ?: return@launch
            // The preferred language is the overlay now, so a native track
            // Media3 default-selected in another language goes quiet —
            // otherwise two languages would render on top of each other.
            selectTrack(C.TRACK_TYPE_TEXT, null, persist = false)
            customSubtitleFile = file
            customSubtitleFromBundle = true
            val label = AudioTrackPolicy.nameFor(picked.language)
                ?: AudioTrackMatcher.displayableLanguageTag(picked.language) ?: "Subtitles"
            _ui.update { it.copy(customSubtitleLoaded = label, selectedSubtitleId = picked.id) }
        }
    }

    /**
     * G7: the Captions menu's pick among the bundle's overlay languages.
     * A switch is a cache lookup + overlay swap ([bundleSubtitleFiles]) —
     * the file for a language is fetched at most once per viewing, and no
     * pick ever rebuilds the media item, so playback never restarts and
     * the position never moves. The native text track goes quiet once the
     * new file is in hand, so the overlay is the only subtitle on screen;
     * the old overlay file stays up until then, so a slow fetch never
     * blanks the subtitles mid-line. A failed fetch says so out loud and
     * leaves the previous subtitle playing. The pick is remembered like
     * any other subtitle pick: the next episode auto-applies this language.
     */
    fun selectBundleSubtitle(option: BundleSubtitleOption, announce: Boolean = false) {
        viewModelScope.launch {
            val file = bundleSubtitleFiles.fileFor(option)
            if (file == null) {
                _events.emit(PlayerEvent.Message("Could not load subtitle file: ${option.label}"))
                return@launch
            }
            // Only now — after the new file is in hand — does the native
            // text track go quiet: a failed fetch leaves the previous
            // subtitle playing instead of silence.
            selectTrack(C.TRACK_TYPE_TEXT, null, persist = false)
            customSubtitleFile = file
            customSubtitleFromBundle = true
            val label = AudioTrackPolicy.nameFor(option.language)
                ?: AudioTrackMatcher.displayableLanguageTag(option.language) ?: option.label
            _ui.update { it.copy(customSubtitleLoaded = label, selectedSubtitleId = option.id) }
            if (announce) {
                _events.emit(PlayerEvent.Message("Subtitles: $label"))
            }
            val language = option.language?.trim()?.takeIf { it.isNotEmpty() }
            if (language != null) {
                settingsRepository.savePreferredSubtitleLanguage(language)
            }
        }
    }

    /**
     * The audio-track cycle affordance: the next playable track, wrapping. Refused out loud
     * when there is nothing to cycle between, because a button that silently does nothing
     * reads as a broken button.
     */
    fun cycleAudioTrack() {
        val state = _ui.value
        val next = AudioTrackPolicy.nextInCycle(state.audioTrackRows(), state.selectedAudioId)
        if (next == null) {
            viewModelScope.launch {
                _events.emit(PlayerEvent.Message("Only one audio track on this print — nothing to switch to"))
            }
            return
        }
        val option = state.audioTracks.firstOrNull { it.id == next } ?: return
        selectAudioTrack(option)
        val name = AudioTrackPolicy.nameFor(option.language)
        viewModelScope.launch {
            _events.emit(PlayerEvent.Message("Audio: ${name ?: option.label}"))
        }
    }

    private fun selectTrack(trackType: Int, option: TrackUiOption?, persist: Boolean = true, announce: Boolean = false) {
        val c = controller ?: return
        var builder = c.trackSelectionParameters.buildUpon()
            .clearOverridesOfType(trackType)
        if (trackType == C.TRACK_TYPE_TEXT) {
            builder = builder.setTrackTypeDisabled(C.TRACK_TYPE_TEXT, option == null)
        }
        if (option != null) {
            builder = builder.setOverrideForType(
                TrackSelectionOverride(option.group, listOf(option.trackIndex)),
            )
        }
        c.trackSelectionParameters = builder.build()
        _ui.update {
            if (trackType == C.TRACK_TYPE_AUDIO) it.copy(selectedAudioId = option?.id)
            else it.copy(selectedSubtitleId = option?.id)
        }
        // PL-15: a policy re-application (persist = false) must never
        // write back to Settings — only the viewer's own pick may. And a
        // hand pick is remembered synchronously here, so the next tracks
        // report enforces the pick while its DataStore save is still in
        // flight (see [manualAudioLanguage]).
        if (!persist) return
        val language = persistedLanguageFor(option)
        if (trackType == C.TRACK_TYPE_AUDIO && language != null) manualAudioLanguage = language
        // PL-4 (player polish): a sheet pick says its name out loud; an
        // auto-apply at load passes announce = false and stays silent, and
        // the audio cycle keeps its own toast (see [cycleAudioTrack]).
        // A policy re-application returns above, so it never announces.
        if (announce) {
            val message = when {
                trackType == C.TRACK_TYPE_AUDIO ->
                    "Audio: ${AudioTrackMatcher.displayAudioName(option?.language, option?.label) ?: "Unknown"}"
                option == null -> "Subtitles off"
                else -> "Subtitles: ${AudioTrackMatcher.displayAudioName(option.language, option.label) ?: "Unknown"}"
            }
            viewModelScope.launch { _events.emit(PlayerEvent.Message(message)) }
        }
        // Remember the pick: the next episode (and the next visit) auto-applies this
        // language, not the old Settings choice. The sync delay is deliberately never
        // saved — it belongs to this viewing. Turning subtitles off is a pick too: it
        // saves the literal "Off", because saving nothing would let the region default
        // (English) come back on the next episode and undo the viewer in front of us.
        if (language != null) {
            viewModelScope.launch {
                if (trackType == C.TRACK_TYPE_AUDIO) settingsRepository.savePreferredAudioLanguage(language)
                else settingsRepository.savePreferredSubtitleLanguage(language)
            }
        } else if (trackType == C.TRACK_TYPE_TEXT) {
            viewModelScope.launch {
                settingsRepository.savePreferredSubtitleLanguage(ServerSettingsRepository.SUBTITLE_OFF)
            }
        }
    }

    // ── Subtitles: settings + external files ─────────────────────────────────────

    /**
     * Change how subtitles look, and remember it. Size, seat, weight, plate and colour are the
     * viewer's own style and survive a restart, a process kill and the next title; the sync
     * offset is the one field this store is never told, because it belongs to one title's
     * file — it is remembered per work in [TitleSyncPrefs] instead, and applied when that
     * title opens.
     */
    fun setSubtitleSettings(settings: SubtitleUiSettings) {
        val style = settings.clamped()
        _ui.update { it.copy(subtitle = style) }
        // F-03: the subtitle-seat drag fires per pointer event and the
        // size/position sliders per tick — the persisted write is debounced
        // (same 500 ms pattern as scheduleSyncPrefsSave) so a drag writes
        // once, with the last value, instead of once per event. The UI
        // updates immediately above; only the DataStore write waits.
        scheduleSubtitleStyleSave()
    }

    /** Debounced persistence for [setSubtitleSettings]; reads the live state at fire time. */
    private var subtitleStyleSaveJob: Job? = null

    private fun scheduleSubtitleStyleSave() {
        subtitleStyleSaveJob?.cancel()
        subtitleStyleSaveJob = viewModelScope.launch {
            delay(SYNC_PREFS_SAVE_DEBOUNCE_MS)
            val style = _ui.value.subtitle
            settingsRepository.saveSubtitleStyle(style)
        }
    }

    /** Bundle-provided or SAF-picked external subtitle. SRT/VTT/ASS → our overlay (delay read
     *  directly, styles kept for ASS); exotic formats → Media3 SubtitleConfiguration (delay via the decoder wrapper). */
    fun addExternalSubtitle(url: String, label: String, formatHint: String) {
        viewModelScope.launch {
            val ext = ExternalSubtitle(
                url = url,
                label = label,
                formatHint = formatHint,
                customRendered = PlaybackMediaItemFactory.isCustomRenderable(formatHint),
            )
            if (ext.customRendered) {
                val text = fetchSubtitleText(url)
                if (text == null) {
                    _events.emit(PlayerEvent.Message("Could not load subtitle file: $label"))
                    return@launch
                }
                // APP-10 open item, resolved: the SRT/VTT/ASS parsers are
                // all defensive (malformed lines return null, numbers parse
                // with *OrNull), so parseOverlay cannot throw on a malformed
                // file — but this is the one unguarded launch in the file,
                // and a parser throw here would crash the app from a
                // viewModelScope coroutine. Guard it anyway and say so out
                // loud with the same message the fetch failure uses.
                val file = runCatching {
                    SubtitleParser.parseOverlay(text, SubtitleFormat.fromFileNameOrMime(formatHint))
                }.getOrNull()
                if (file == null) {
                    _events.emit(PlayerEvent.Message("Could not load subtitle file: $label"))
                    return@launch
                }
                customSubtitleFile = file
                customSubtitleFromBundle = false
                _ui.update { it.copy(customSubtitleLoaded = label) }
            } else {
                val bundle = store.bundle.value
                val index = store.activeRenditionIndex.value
                val rendition = bundle?.renditions?.getOrNull(index)
                val c = controller
                if (bundle == null || rendition == null || c == null || c.mediaItemCount == 0) return@launch
                val natives = _ui.value.nativeExternals + ext
                val item = PlaybackMediaItemFactory.build(
                    rendition = rendition,
                    target = bundle.target,
                    title = _ui.value.pendingTitle ?: rendition.displayLabel(),
                    externalSubtitles = natives,
                )
                c.replaceMediaItem(index, item)
                c.seekTo(_ui.value.positionMs)
                c.prepare()
                _ui.update { it.copy(nativeExternals = natives) }
            }
        }
    }

    fun removeCustomSubtitle() {
        customSubtitleFile = null
        customSubtitleFromBundle = false
        // G7: removing a bundle subtitle also drops its checkmark — the
        // id belongs to this bundle's rows, and a stale one would checkmark
        // a row that is no longer playing. A SAF file never sets the id,
        // so it is untouched here.
        _ui.update { state ->
            state.copy(
                customSubtitleLoaded = null,
                selectedSubtitleId = state.selectedSubtitleId
                    ?.takeUnless { it.startsWith("bundle-sub-") },
            )
        }
    }

    /**
     * Chunk 2 (2026-11-29, D-GAP-3): the subtitle fetch's own client —
     * the same debug-only timing interceptor as the catalog client, so
     * a failed subtitle fetch is visible in diagnostics instead of
     * invisible. One client for the ViewModel's lifetime, not one per
     * fetch: the interceptor is stateless, and a fresh client per call
     * would churn connection pools. Null (release) adds nothing.
     */
    private val subtitleClient: okhttp3.OkHttpClient by lazy {
        okhttp3.OkHttpClient.Builder()
            .apply { diagnosticsTimingInterceptor()?.let { addInterceptor(it) } }
            .build()
    }

    /**
     * G1 (9 Dec 2026): the subtitle fetch goes through the same
     * per-item header mechanism as playback — the active rendition's
     * own headers ride the request, so a header-gated subtitle host
     * answers instead of 403ing. A bundle track and a user-picked file
     * both resolve against the rendition now playing: a subtitle URL
     * belongs to the link it came with, and no other rendition's
     * headers would be right for it. A rendition with no headers
     * fetches exactly as before, and any session cookie the host sets
     * is harvested for later requests to it.
     */
    private suspend fun fetchSubtitleText(url: String): String? = withContext(Dispatchers.IO) {
        try {
            when {
                url.startsWith("content://") ->
                    appContext.contentResolver.openInputStream(Uri.parse(url))?.use { stream ->
                        stream.bufferedReader().readText().takeIf { it.length < MAX_SUBTITLE_BYTES }
                    }
                url.startsWith("http://") || url.startsWith("https://") -> {
                    // G7 + #1: headers come from the subtitleHeaderProvider
                    // seam (default: the active rendition's
                    // PlaybackInfo.httpHeaders, the same source #1 uses) and
                    // are applied via #1's applyPerItemHeaders (sanitised,
                    // session-cookie aware) — a header-gated subtitle host
                    // fails without them.
                    val headers = subtitleHeaderProvider.headersFor(url)
                    val request = okhttp3.Request.Builder().url(url)
                        .applyPerItemHeaders(headers, url)
                        .build()
                    subtitleClient.newCall(request).execute().use { response ->
                        CookieSessionStore.shared.harvestFrom(url, response)
                        if (!response.isSuccessful) null
                        else response.body?.string()?.takeIf { it.length < MAX_SUBTITLE_BYTES }
                    }
                }
                else -> null
            }
        } catch (_: Exception) {
            null
        }
    }

    /** Active subtitle lines for the custom overlay (delay applied here — MX subtitle sync). */
    fun overlayCues(positionMs: Long): List<OverlayCue> {
        val file = customSubtitleFile ?: return emptyList()
        return file.activeOverlayCues(positionMs, _ui.value.subtitle.delayMs)
    }

    /**
     * Move the subtitle seat (the strip-drag gesture). Persisted like the other style
     * fields — a viewer who watches with the text higher expects it higher next time too.
     */
    fun setSubtitleBottomFraction(fraction: Float) {
        setSubtitleSettings(_ui.value.subtitle.copy(bottomFraction = fraction))
    }

    /**
     * Jump to the previous/next subtitle line — the strip flick. Overlay files only: the
     * native path has no cue list (`Player.Listener.onCues` gives the current cues, never
     * the neighbours), so a native track says so out loud instead of pretending to jump.
     * The seek honours `seekEnabled`, like every other seek path.
     */
    fun jumpSubtitleLine(next: Boolean) {
        val file = customSubtitleFile
        if (file == null) {
            // Video-audit #34 (27 Nov 2026): the old message — "Line jump
            // needs an external subtitle file" — is developer-speak the
            // viewer cannot act on, and it fired on a local file with no
            // subtitles at all, where the flick has nothing to jump
            // between. It stays silent there now: no subtitles, no toast.
            // When subtitles DO exist (a native track, whose cue list the
            // player cannot walk), the jump is still impossible — but the
            // message says so in plain words.
            val hasSubtitles = _ui.value.subtitleTracks.isNotEmpty() ||
                _ui.value.customSubtitleLoaded != null
            if (hasSubtitles) {
                viewModelScope.launch {
                    _events.emit(
                        PlayerEvent.Message("Can't jump between subtitle lines for this video"),
                    )
                }
            }
            return
        }
        val virtual = _ui.value.positionMs - _ui.value.subtitle.delayMs
        val target = if (next) SubtitleLineJump.nextStart(file.cueBoundaries(), virtual)
        else SubtitleLineJump.prevStart(file.cueBoundaries(), virtual)
        if (target == null) {
            viewModelScope.launch {
                _events.emit(
                    PlayerEvent.Message(if (next) "No next subtitle line" else "No previous subtitle line"),
                )
            }
            return
        }
        seekTo(target)
    }

    // ── Sleep timer (fade-out per MX behavior) ───────────────────────────────────

    fun startSleepCountdown(ms: Long) {
        sleepTimer.start(ms)
        _ui.update { it.copy(sleep = sleepTimer.snapshot()) }
    }

    fun sleepAtVideoEnd() {
        sleepTimer.armEndOfVideo()
        _ui.update { it.copy(sleep = sleepTimer.snapshot()) }
    }

    fun cancelSleep() {
        sleepTimer.cancel()
        _ui.update { it.copy(sleep = sleepTimer.snapshot()) }
        applyPlayerVolume() // restore the full mix immediately
    }

    private fun applySleep(tick: SleepTick) {
        _ui.update { it.copy(sleep = tick.state) }
        // The fade multiplies the SAME product as the boost (see [applyPlayerVolume]); two
        // writers of `volume` would each overwrite the other's factors.
        applyPlayerVolume()
        if (tick.shouldPause) {
            controller?.pause()
            viewModelScope.launch { _events.emit(PlayerEvent.Message("Sleep timer — playback paused")) }
            cancelSleep()
        }
    }

    /** END_OF_VIDEO sleep is enforced on the ended signal. */
    private fun handleSleepEndOfVideo() {
        if (_ui.value.sleep.mode == SleepMode.END_OF_VIDEO) {
            cancelSleep()
            viewModelScope.launch { _events.emit(PlayerEvent.Message("Sleep timer — video finished")) }
        }
    }

    /**
     * Series auto-delete (Session 123): a series episode the viewer just
     * finished, whose keep is complete, deletes itself — the same promise the
     * Downloads sweep already keeps for movies, extended to the one case the
     * sweep cannot identify. The sweep matches by title against movie rows
     * only, because one watched episode must never delete the whole season;
     * here the identity is exact instead — this player holds the episode's
     * own cache key, and only a complete keep (`KeepUiState.Stored`) is
     * touched, so a keep still fetching is left alone. Movies keep their
     * sweep and are never touched here; the message names what went, so the
     * deletion is never silent.
     */
    /**
     * What the player just auto-deleted, held so Undo can re-queue it:
     * the handle is the only way back, and the bytes are gone — Undo
     * downloads the episode again from scratch, it does not restore it.
     */
    private data class AutoDeletedEpisode(
        val handle: String,
        val title: String,
        val printLabel: String,
        val resumable: Boolean,
        val postId: Int,
        val episode: Int,
    )

    private var lastAutoDeletedEpisode: AutoDeletedEpisode? = null

    private fun maybeAutoDeleteWatchedEpisode() {
        if (!autoDeleteWatched) return
        val bundle = store.bundle.value ?: return
        val target = bundle.target
        val episode = target.episode.takeIf { it > 0 } ?: store.currentSyncScope()?.episode ?: 0
        if (episode <= 0) return
        if (_ui.value.keep !is KeepUiState.Stored) return
        val engine = CacheEngineHolder.engine ?: return
        val key = store.cacheKey() ?: return
        // Capture the re-keep data BEFORE the delete: the rendition is
        // the episode's own handle, print label and resumable flag, and
        // the title is the title the player is showing for it.
        val rendition = store.activeRendition()
        val handle = rendition?.playback?.streamId?.takeIf { it.isNotBlank() }
        val deleted = handle?.let {
            AutoDeletedEpisode(
                handle = it,
                title = _ui.value.pendingTitle ?: "Episode $episode",
                printLabel = rendition.displayLabel(),
                resumable = rendition.playback.resumable,
                postId = target.id,
                episode = episode,
            )
        }
        viewModelScope.launch {
            runCatching { engine.cancelKeep(key) }
            if (deleted != null) {
                lastAutoDeletedEpisode = deleted
                _events.emit(PlayerEvent.MessageWithUndo("Deleted Episode $episode — you finished watching it."))
            } else {
                _events.emit(PlayerEvent.Message("Deleted Episode $episode — you finished watching it."))
            }
        }
    }

    /**
     * Undo the player's auto-delete of a finished episode: re-queue it
     * from the held handle, so it downloads again from scratch. The
     * notice says what happened; a keep whose handle is gone cannot come
     * back, and there is nothing to undo twice.
     */
    fun undoAutoDeletedEpisode() {
        val deleted = lastAutoDeletedEpisode ?: return
        lastAutoDeletedEpisode = null
        viewModelScope.launch {
            val outcome = runCatching {
                cacheRepository.keep(
                    handle = deleted.handle,
                    title = deleted.title,
                    sizeBytes = null,
                    resumable = deleted.resumable,
                    printLabel = deleted.printLabel,
                    postId = deleted.postId,
                )
            }.getOrNull()
            val message = when (outcome) {
                is KeepOutcome.Enqueued, is KeepOutcome.AlreadyKept ->
                    "Downloading Episode ${deleted.episode} again."
                is KeepOutcome.NoSpace ->
                    "Not enough free space to download Episode ${deleted.episode} again."
                else -> "Could not re-queue Episode ${deleted.episode} — its copy is gone."
            }
            _events.emit(PlayerEvent.Message(message))
        }
    }

    /**
     * Smart Downloads (plan E2): an episode just ended, so the next
     * unwatched episode of the same series can download itself on Wi-Fi.
     * Fire-and-forget and silent on failure — the end card is not the
     * place to report a download that did not start, and the Downloads
     * screen's catch-up pass is the visible one.
     */
    private fun onEpisodeEndedSmartDownloads() {
        val target = store.bundle.value?.target ?: return
        if (target.episode <= 0 || target.id <= 0) return
        viewModelScope.launch {
            runCatching {
                smartDownloads.onEpisodeFinished(
                    postId = target.id,
                    season = target.season,
                    episode = target.episode,
                    workRef = target.workKey,
                )
            }
        }
    }

    // ── Episode progression + offsets ────────────────────────────────────────────

    private fun handleCrossEpisodeAction(action: NextEpisodeAction) {
        store.clearNextEpisode()
        when (action) {
            is NextEpisodeAction.NextBundleRequest -> viewModelScope.launch {
                // The autoplay-next switch (plan §5 step 10, P36) is the promise: with it
                // off, the episode ends on the Next Episode button instead of advancing.
                // The action is already consumed above, so the button re-derives the next
                // episode through requestNextEpisode — nothing here fires twice.
                // Data Saver mode (Dec 2026): the next episode is a video the
                // viewer never asked for — on mobile data with Data Saver on
                // it does not start itself. The viewer can still tap Next
                // Episode; only the automatic advance is held back.
                val onWifi = connectivityProbe.current() == NetworkClass.WIFI
                if (!shouldAutoAdvance(DataSaver.autoplayAllowed(autoplayNext, dataSaver, onWifi), action)) {
                    _ui.update { it.copy(endedHasNextEpisode = true) }
                    return@launch
                }
                // Session 123 (PL-1): the episode no longer advances the instant it
                // ends. The viewer gets ten seconds and a Cancel first — and PL-8
                // (player polish): the countdown never advances on its own. At
                // zero it yields to the EndedButtons, so the next episode starts
                // only on an explicit tap (Play now during the countdown, or
                // Next Episode after it).
                startAutoplayCountdown(action)
            }

            is NextEpisodeAction.CalibrationNeeded -> _ui.update {
                it.copy(
                    calibration = CalibrationState(
                        targetEpisode = action.nextEpisode,
                        warning = action.packWarning
                            ?: "Packed file — where does Episode ${action.nextEpisode} start?",
                    ),
                )
            }

            else -> Unit
        }
    }

    /**
     * REA #1: the post-play previews for the title that just ended — the
     * server's related titles (GET /api/v1/related, the same answer Home's
     * "Because you watch" rail reads), merged and capped by
     * [mergePostPlayPreviews]. A failed fetch is an empty row, never a
     * placeholder: the load is best-effort, the end card is not. Cancelled
     * and re-run on every end, so a replay never wears the last title's tiles.
     */
    private var postPlayPreviewsJob: Job? = null

    private fun loadPostPlayPreviews() {
        postPlayPreviewsJob?.cancel()
        postPlayPreviewsJob = viewModelScope.launch {
            val seedPostId = store.bundle.value?.target?.id?.takeIf { it > 0 }
                ?: store.currentSyncScope()?.postId?.takeIf { it > 0 }
            val similar = if (seedPostId != null) {
                runCatching {
                    catalogRepository.getRelated(workId = seedPostId, page = 1, limit = 6)
                }.getOrNull()?.results.orEmpty()
            } else {
                emptyList()
            }
            _ui.update { it.copy(postPlayPreviews = mergePostPlayPreviews(similar)) }
        }
    }

    /** REA #1: a post-play preview tile was tapped — open that title's Detail. */
    fun openPost(postId: Int) {
        viewModelScope.launch { _events.emit(PlayerEvent.OpenPost(postId)) }
    }

    /**
     * The autoplay-next countdown (Session 123, PL-1; PL-8 player polish).
     *
     * The state is the pure [AutoplayCountdown] ticking once a second. The
     * countdown is a heads-up, not a fuse: at zero it yields to the
     * EndedButtons, exactly as Cancel does — the next episode starts only
     * on an explicit tap (Play now during the countdown, or Next Episode
     * after it). Cancelling the job (the viewer's Cancel, a manual Next, a
     * new bundle, or the ViewModel dying) drops the held action without
     * firing it: a countdown that never reaches zero advances nothing,
     * and neither does one that does.
     */
    private fun startAutoplayCountdown(action: NextEpisodeAction.NextBundleRequest) {
        clearAutoplayCountdown()
        pendingAutoplayAction = action
        autoplayCountdownJob = viewModelScope.launch {
            var countdown = AutoplayCountdown.start()
            while (true) {
                _ui.update { it.copy(autoplayCountdownSeconds = countdown.secondsLeft) }
                delay(1_000L)
                countdown = countdown.tick() ?: break
            }
            // PL-8 (player polish): "do nothing and something happens" ends
            // here. The old code advanced the episode at zero (Session 126's
            // sponsor-seam removal kept the advance, just unblocked it);
            // now zero yields to the buttons and the held action is dropped.
            pendingAutoplayAction = null
            _ui.update { it.copy(autoplayCountdownSeconds = null, endedHasNextEpisode = true) }
        }
    }

    /** The countdown's Cancel: stay on the ended episode and offer the buttons instead. */
    fun cancelAutoplayCountdown() {
        clearAutoplayCountdown()
        _ui.update { it.copy(autoplayCountdownSeconds = null, endedHasNextEpisode = true) }
    }

    /** Drops the countdown and its held action without firing either. */
    private fun clearAutoplayCountdown() {
        autoplayCountdownJob?.cancel()
        autoplayCountdownJob = null
        pendingAutoplayAction = null
        _ui.update { it.copy(autoplayCountdownSeconds = null) }
    }

    /** "Mark current position as Episode N start" — calibrates the pack offset. */
    fun calibrateEpisodeStart(episodeNumber: Int) {
        val bundle = store.bundle.value ?: return
        val rendition = store.activeRendition() ?: return
        val position = controller?.currentPosition ?: _ui.value.positionMs
        val report = EpisodeOffsets.buildReport(
            target = bundle.target,
            rendition = rendition,
            episodeNumber = episodeNumber,
            offsetMs = position,
            chapterTitle = null,
        )
        if (report == null) {
            viewModelScope.launch {
                _events.emit(PlayerEvent.Message("This link has no stable work identity — offset not reported"))
            }
            return
        }
        store.learnedOffsets.learn(report, store.offsetReporter)
        _ui.update { it.copy(calibration = null) }
        // The server post (Session 123): the catalog's own episode id rides on
        // the coverage's enumerated episodes. When it resolves, the offset is
        // shared with every later viewer at once; when it does not (an older
        // bundle without episode ids), the local learned offset still stands
        // and the deferred reporter keeps the report queued for the server.
        val episodeId = rendition.coverage.episodes
            .firstOrNull { it.number == episodeNumber }
            ?.episodeId
        viewModelScope.launch {
            val shared = episodeId?.let {
                catalogRepository.reportEpisodeOffset(
                    episodeId = it,
                    offsetSeconds = report.offsetSeconds,
                    chapterTitle = report.chapterTitle,
                    releaseLabel = report.releaseLabel,
                )
            } == true
            val queued = !shared && store.offsetReporter is DeferredOffsetReporter
            _events.emit(
                PlayerEvent.Message(
                    "Episode $episodeNumber marked at ${(position / 1000L).formatTime()}" +
                        (if (shared) " (shared with the server)" else if (queued) " (queued for server)" else ""),
                ),
            )
        }
    }

    /** Open the calibration dialog manually (menu path) for the current target episode. */
    fun openCalibration() {
        val bundle = store.bundle.value
        val current = bundle?.target?.episode?.takeIf { it > 0 } ?: 1
        _ui.update {
            it.copy(
                calibration = CalibrationState(
                    targetEpisode = current,
                    warning = "Scrub/pause exactly where this episode starts in the packed " +
                        "file, then mark it. Offsets feed the shared cat_offsets ledger.",
                ),
            )
        }
    }

    fun dismissCalibration() {
        _ui.update { it.copy(calibration = null) }
    }

    // ── Signature feature: watching → keeping ────────────────────────────────────

    /**
     * Re-attaches the cache observer to the CURRENT rendition (called on every switch).
     *
     * With the operator's downloads switch off the chip is removed rather than left clickable:
     * [KeepUiState.Unavailable] is the state this screen already renders as "no keep here".
     */
    fun refreshKeepState() {
        keepJob?.cancel()
        latestSnapshot = null
        // Player review D3: keepRequested is the user-tap flag the old time-row
        // status gated on (P1-16: the gate moved with the status into the
        // time row; removal candidate 14 removed the row — it duplicated
        // the Downloads tab — and the flag now only marks whose tap the
        // keep was).
        // A new title, episode or rendition has had no tap yet — a stale
        // true from the previous title would un-silence its automatic
        // ahead-window keep. (A rendition Auto switches to mid-keep returns
        // to today's behaviour for that rendition: the adopt continues
        // engine-side and Downloads shows it.)
        _ui.update { it.copy(keepRequested = false) }
        val engine = CacheEngineHolder.engine
        val key = store.cacheKey()
        if (engine == null || key == null || !downloadsAllowed ||
            store.bundle.value?.target?.kind == "local"
        ) {
            _ui.update { it.copy(keep = KeepUiState.Unavailable, keepRequested = false) }
            return
        }
        keepJob = viewModelScope.launch {
            engine.observe(key).collect { snapshot ->
                latestSnapshot = snapshot
                _ui.update { it.copy(keep = CacheAffordance.uiStateFor(snapshot, it.keepRequested)) }
            }
        }
    }

    private var latestSnapshot: CacheSnapshot? = null

    /** The *Keep this* button. Hands engine position + already-fetched bytes, never restarts. */
    fun keepCurrent() {
        // PL-5: a local file is already on this device — there is nothing to keep, and
        // the tap says so instead of offering a download of a file that is already here.
        if (store.bundle.value?.target?.kind == "local") {
            viewModelScope.launch {
                _events.emit(PlayerEvent.Message("Already on this device"))
            }
            return
        }
        if (!downloadsAllowed) {
            viewModelScope.launch {
                _events.emit(PlayerEvent.Message("Keeping files for offline is switched off for this server"))
            }
            return
        }
        // Session 123: the same Wi-Fi-only gate the detail screen's Keep
        // honours. A hundreds-of-megabytes download starting on mobile data
        // because the viewer tapped Keep mid-playback is the expensive
        // mistake the switch exists to prevent — the message says where the
        // switch lives, so the tap is never left guessing.
        if (DataSaver.wifiOnlyBlocks(wifiOnlyDownloads, connectivityProbe.current() == NetworkClass.WIFI)) {
            viewModelScope.launch {
                _events.emit(PlayerEvent.Message("Wi-Fi only is on — connect to Wi-Fi to download this title. You can change it in Settings."))
            }
            return
        }
        val engine = CacheEngineHolder.engine
        val key = store.cacheKey()
        val c = controller
        if (engine == null || key == null) {
            viewModelScope.launch {
                _events.emit(PlayerEvent.Message("Download engine not wired into this build yet"))
            }
            return
        }
        val rendition = store.activeRendition() ?: return
        _ui.update { it.copy(keepRequested = true) }
        viewModelScope.launch {
            val request = CacheAffordance.buildAdoptRequest(
                key = key,
                snapshot = latestSnapshot,
                positionMs = c?.currentPosition ?: _ui.value.positionMs,
                bufferedMs = c?.bufferedPosition ?: _ui.value.positionMs,
                durationMs = _ui.value.durationMs,
                expectedTotalBytes = rendition.print.sizeBytes.takeIf { it > 0 },
                resumable = rendition.playback.resumable || rendition.playback.acceptsRanges == true,
                printLabel = rendition.displayLabel(),
                // DL-4 (7 Dec 2026): the keep carries the title being kept —
                // the staged title first, then the catalog post the sync
                // scope names (an in-memory lookup, never a fetch), so a
                // keep started where the staged title never landed still
                // names its work instead of reading "Untitled download".
                // A title that is still unknown stays blank: the row falls
                // back honestly rather than wearing a quality label as a name.
                title = _ui.value.pendingTitle?.takeIf { it.isNotBlank() }
                    ?: store.currentSyncScope()?.postId?.takeIf { it > 0 }
                        ?.let { catalogRepository.cachedPost(it) }
                        ?.let { it.cleanTitle?.takeIf { t -> t.isNotBlank() } ?: it.title.takeIf { t -> t.isNotBlank() } }
                    .orEmpty(),
                // The staged sync scope carries this work's post id (Detail
                // staged it at play time); without it the keep can never be
                // matched by the Downloads auto-delete sweep, so it is kept.
                postId = store.currentSyncScope()?.postId ?: 0,
            )
            val result = try {
                engine.adopt(request)
            } catch (t: Throwable) {
                KeepResult.Failed(t.message ?: "engine error")
            }
            _ui.update { it.copy(keep = keepUiFor(result), keepRequested = result is KeepResult.Stored) }
            _events.emit(PlayerEvent.Message(keepMessage(result)))
        }
    }

    private fun keepUiFor(result: KeepResult): KeepUiState = when (result) {
        is KeepResult.Stored -> KeepUiState.Stored(result.playableOffline, null)
        is KeepResult.OnlyPlayableInApp -> KeepUiState.Blocked(
            CacheState.APP_PRIVATE_ONLY,
            // A null window is the pinned answer the tap above produced — no auto-delete — so it
            // gets the words that are true for it. "TTL unknown" would describe a missing number
            // with the vocabulary of a promise kept forever.
            "Kept — playable in ${Brand.shortName} only" +
                (result.ttlSeconds?.let { " (${it / 3600} h)" } ?: " until you delete it"),
        )
        is KeepResult.StorageFull -> KeepUiState.Blocked(
            CacheState.STORAGE_FULL,
            "Storage full: need ${CacheAffordance.formatBytes(result.requiredBytes)}, " +
                "${CacheAffordance.formatBytes(result.availableBytes)} free",
        )
        is KeepResult.Interrupted -> KeepUiState.Blocked(
            CacheState.INTERRUPTED,
            "Interrupted at ${CacheAffordance.formatBytes(result.fetchedBytes)}" +
                (if (result.willAutoResume) " — resuming" else ""),
        )
        is KeepResult.Failed -> KeepUiState.Blocked(CacheState.FAILED, result.message)
        KeepResult.EngineNotWired -> KeepUiState.Unavailable
    }

    private fun keepMessage(result: KeepResult): String = when (result) {
        is KeepResult.Stored -> "Kept for offline"
        is KeepResult.OnlyPlayableInApp -> "Kept — file is app-private (playable here only)"
        is KeepResult.StorageFull -> "Storage full — free up space and keep again"
        is KeepResult.Interrupted -> "Keep interrupted — will resume"
        is KeepResult.Failed -> "Keep failed: ${result.message}"
        KeepResult.EngineNotWired -> "Keep engine not available in this build"
    }

    // ── GiveUp / external handoff helpers for the screen ────────────────────────

    fun openWithExternalPlayer() {
        val url = store.activeRendition()?.playback?.playUrl ?: return
        viewModelScope.launch { _events.emit(PlayerEvent.OpenExternalPlayer(url)) }
    }

    /** User dismissed the giveUp card. */
    fun dismissGiveUp() {
        // PL-14: a dismiss cancels the pending automatic retry too —
        // the viewer said no, the app must not retry behind their back.
        rateLimitRetryJob?.cancel()
        rateLimitRetryJob = null
        store.clearGaveUp()
    }

    fun dismissSettledBanner() {
        store.clearSettledBanner()
        _ui.update { it.copy(settledBanner = null) }
    }

    override fun onCleared() {
        rememberResume()
        tickerJob?.cancel()
        keepJob?.cancel()
        settingsJob?.cancel()
        bingeResolveJob?.cancel()
        bingePrefetchJob?.cancel()
        // Video-audit #2 (27 Nov 2026): releasing the controller alone
        // does NOT stop playback — the player lives in the
        // MediaSessionService, and a released controller leaves its
        // ExoPlayer playing with no UI, which is how the Madani audio kept
        // playing after Back to the Live TV grid. Stop the session player
        // first (after rememberResume, so the position is banked before
        // the stop resets it), then release the controller. A cast
        // receiver is the exception: MX #9 says the TV keeps playing after
        // the phone app dies, so a casting exit never stops the session.
        if (!_ui.value.isCasting) {
            runCatching { controller?.pause() }
            runCatching { controller?.stop() }
        }
        _player.value = null
        controller?.removeListener(playerListener)
        controller?.release()
        controller = null
        super.onCleared()
    }

    companion object {
        const val RESUME_PROMPT_THRESHOLD_MS = 10_000L
        const val MAX_SUBTITLE_BYTES = 4_000_000

        /** At most one local history write per this interval; a forced stop always writes. */
        const val HISTORY_WRITE_INTERVAL_MS = 15_000L

        /** REA #3: a slider drag saves its sync offsets once, not once per frame. */
        const val SYNC_PREFS_SAVE_DEBOUNCE_MS = 500L

        /** PL-14 (7 Dec 2026): the wait before the one automatic retry after a rate-limit refusal. */
        const val RATE_LIMIT_AUTO_RETRY_MS = 5_000L
    }
}

/** Long → "h:mm:ss" / "m:ss" — top-level so both ViewModel and UI can reuse it. */
fun Long.formatTime(): String {
    val totalSeconds = this / 1000
    val seconds = totalSeconds % 60
    val minutes = (totalSeconds / 60) % 60
    val hours = totalSeconds / 3600
    return if (hours > 0) "%d:%02d:%02d".format(hours, minutes, seconds)
    else "%d:%02d".format(minutes, seconds)
}

/** What the screen must route elsewhere (next-episode bundle, external hand-off). */
sealed class PlayerEvent {
    data class Message(val text: String) : PlayerEvent()
    /**
     * Like [Message], but the screen offers Undo: the viewer just lost a
     * download they may still want. Smart Downloads' auto-delete of a
     * finished episode is the only sender today.
     */
    data class MessageWithUndo(val text: String) : PlayerEvent()
    data class PlayNextEpisode(val workKey: String?, val postId: Int?, val season: Int, val episode: Int) : PlayerEvent()
    data class OpenExternalPlayer(val url: String) : PlayerEvent()
    /** SC.24: share-a-moment text for the system share sheet. */
    /**
     * REA #1: a post-play preview tile was tapped — open that title's
     * Detail. The screen owns the navigation; the VM only names the post.
     */
    data class OpenPost(val postId: Int) : PlayerEvent()
    data class ShareMoment(val text: String) : PlayerEvent()
    /**
     * MX #7 — Kids Lock: the unlock FAB was tapped while kids mode is on.
     * The screen raises the PIN pad on this; the PIN's success unlocks
     * through [PlayerViewModel.unlockWithKidsPin].
     */
    data object RequestKidsPin : PlayerEvent()
}

@OptIn(UnstableApi::class)
internal object TrackMapper {

    /** Rows for the audio/text selection sheets, rebuilt from the controller's [Tracks]. */
    fun options(tracks: Tracks, trackType: Int): List<TrackUiOption> {
        val out = ArrayList<TrackUiOption>()
        tracks.groups.forEachIndexed { groupIndex, group ->
            if (group.type != trackType) return@forEachIndexed
            for (i in 0 until group.length) {
                val format = group.getTrackFormat(i)
                val fallback = if (trackType == C.TRACK_TYPE_AUDIO) "Audio ${i + 1}" else "Subtitle ${i + 1}"
                out.add(
                    TrackUiOption(
                        id = "g$groupIndex-t$i",
                        group = group.mediaTrackGroup,
                        trackIndex = i,
                        // A track's own label, else its language, else the
                        // numbered fallback — but never a placeholder: a muxer
                        // writes "und" for an unrecorded language, and a bare
                        // "und" as the row's label is the same leak as the
                        // catalog's "Unknown". Video-audit #17 (27 Nov 2026):
                        // a muxer-generated id ("audio_0") is the same leak —
                        // it falls through to the language's real name
                        // ("Urdu") before the numbered fallback, so no sheet
                        // or status line ever prints an internal id.
                        label = AudioTrackMatcher.displayableLanguageTag(format.label?.toString())
                            ?.takeUnless { AudioTrackMatcher.isRawTrackId(it) || AudioTrackMatcher.isSiteTagLabel(it) }
                            ?: AudioTrackMatcher.displayName(format.language)
                            ?: AudioTrackMatcher.displayableLanguageTag(format.language)
                            ?: fallback,
                        language = format.language,
                        supported = group.isTrackSupported(i),
                        selected = group.isTrackSelected(i),
                    ),
                )
            }
        }
        return out
    }

    /** A1: the selected video track's Format — height/bitrate of the variant actually playing; null when no video track is selected. */
    fun selectedVideoFormat(tracks: Tracks): Format? {
        for (group in tracks.groups) {
            if (group.type != C.TRACK_TYPE_VIDEO) continue
            for (i in 0 until group.length) {
                if (group.isTrackSelected(i)) return group.getTrackFormat(i)
            }
        }
        return null
    }

    /** Selected video fps for frame-stepping math; null when unknown (Format.frameRate field). */
    fun selectedVideoFrameRate(tracks: Tracks): Float? {
        for (group in tracks.groups) {
            if (group.type != C.TRACK_TYPE_VIDEO) continue
            for (i in 0 until group.length) {
                if (group.isTrackSelected(i)) {
                    val rate = group.getTrackFormat(i).frameRate
                    if (rate > 0f) return rate
                }
            }
        }
        return null
    }
}

/**
 * The language a live track pick writes back to Settings, or null when the pick
 * says nothing about the standing preference. A picked track's language is the
 * viewer's choice for this show and the next visit; turning subtitles off is
 * viewing-scoped — it must not delete the stored language, or the next episode
 * would start silent for a viewer who wants Hindi. A track with no language tag
 * has nothing to persist either.
 *
 * Top-level (not a ViewModel member) so the unit test can call it directly — the
 * ViewModel's eight injected deps have no fakes anywhere in the repo.
 */
internal fun persistedLanguageFor(option: TrackUiOption?): String? =
    option?.language?.trim()?.takeIf { it.isNotEmpty() }

/**
 * What one `/api/v1/stream` lookup established: the body if there was one, the status if the
 * transport answered, and [noAnswer] when nothing came back at all. See
 * `viewmodel/AdultPolicy.serverAnswerFor` for what each combination is allowed to conclude.
 */
data class HandleProbe(
    val response: com.raddstream.app.network.models.StreamResponse?,
    val httpStatus: Int?,
    val bodyClaimsSuccess: Boolean?,
    val noAnswer: Boolean,
) {
    val answer: AdultPolicy.ServerAnswer
        get() = AdultPolicy.serverAnswerFor(httpStatus, response?.success ?: bodyClaimsSuccess, noAnswer)
}

/** The only wording a refused successor may get. No title, no handle, no upstream address. */
private const val NEXT_UNAVAILABLE = "The next episode is no longer offered by this server."

/**
 * P2-3 (audit B-20): how long a double-tap ripple stays accumulable — a
 * second double-tap on the same side inside this window adds its seconds
 * to the pill instead of replacing it. Matches the 900 ms lifetime
 * PlayerScreen clears the ripple on.
 */
internal const val RIPPLE_ACCUMULATION_WINDOW_NS = 900_000_000L
