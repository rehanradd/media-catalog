@file:androidx.annotation.OptIn(UnstableApi::class)
// Kotlin's `@file:OptIn` above satisfies the *compiler*; Media3's opt-in rule is enforced a
// second time by the lint check `UnsafeOptInUsageError`, which only reads
// `androidx.annotation.OptIn`. Both are required, and the class-level one below is what clears
// the five `AspectRatioFrameLayout` constant references in this enum.
package com.raddstream.app.player

import androidx.compose.ui.geometry.Offset
import androidx.media3.common.TrackGroup
import androidx.media3.common.util.UnstableApi
import androidx.media3.ui.AspectRatioFrameLayout
import com.raddstream.app.player.audio.EqState

/**
 * Immutable value types the player screen renders. Kept in the `player` package (Android
 * types only in [TrackUiOption.group]) so `PlayerViewModel` stays a thin driver and the
 * screen stays a thin renderer.
 */

/**
 * Video sizing, mapped 1:1 to Media3's [AspectRatioFrameLayout] resize modes (constants
 * verified in 1.3.1 source: FIT=0, FIXED_WIDTH=1, FIXED_HEIGHT=2, FILL=3, ZOOM=4).
 * MX's cycle is fit → stretch → zoom; ours cycles through all five real modes.
 */
@androidx.annotation.OptIn(UnstableApi::class)
enum class AspectMode(val label: String, val resizeMode: Int) {
    FIT("Fit", AspectRatioFrameLayout.RESIZE_MODE_FIT),
    FILL("Stretch", AspectRatioFrameLayout.RESIZE_MODE_FILL),
    ZOOM("Zoom", AspectRatioFrameLayout.RESIZE_MODE_ZOOM),
    FIXED_WIDTH("Width", AspectRatioFrameLayout.RESIZE_MODE_FIXED_WIDTH),
    FIXED_HEIGHT("Height", AspectRatioFrameLayout.RESIZE_MODE_FIXED_HEIGHT),
    ;

    companion object {
        fun nextOf(mode: AspectMode): AspectMode = entries[(mode.ordinal + 1) % entries.size]
    }
}

/**
 * How much chrome the player paints over the picture.
 *
 * [STANDARD] is the MX-style three-zone chrome every control lives in. [PURE_CINEMA] is the
 * Ghost mode: no pause scrim, no giant centre play button, no full-width top and bottom
 * bars — the whole frame is picture, and the only chrome left is a translucent strip at the
 * edges that fades out with the same timer the normal bars use. Entering it is a deliberate
 * choice (a button in the standard bottom row), leaving it is one tap of that same edge
 * strip, so a viewer can never be trapped in a chrome-less frame they cannot escape.
 *
 * Ghost mode does not remove feedback, only furniture: buffering, the seek acknowledgements,
 * the failover cards and the give-up card all still show, because a viewer who cannot find
 * the pause button is worse off than one who sees a spinner.
 */
enum class ViewMode(val label: String) {
    STANDARD("Full chrome"),
    PURE_CINEMA("Ghost"),
    ;

    companion object {
        fun nextOf(mode: ViewMode): ViewMode = entries[(mode.ordinal + 1) % entries.size]

        /** Storage contract: an unknown or absent name is the mode nobody opted into. */
        fun fromName(name: String?): ViewMode = entries.firstOrNull { it.name == name } ?: STANDARD
    }
}

/**
 * What the player owes the viewer while the picture they asked for is not on screen yet.
 *
 * The screen used to paint nothing at all in that window: a black frame from the moment the
 * route opened until Media3 decoded its first frame, which on a slow resolver or a cold
 * service start is indistinguishable from a crash. The phase is DERIVED, never stored — the
 * fields below are the ones the listener already publishes — so no second source of truth
 * can disagree with the player about whether it is still coming.
 *
 * [CONNECTING_PLAYER] is the window before the `MediaController` exists; [STARTING] is every
 * moment after that where no file has been loaded yet. A stall once the file IS loaded is not
 * a start at all, so it is [NONE] and the plain buffering spinner owns it; a viewer's own
 * pause is neither.
 */
enum class StartPhase(val label: String) {
    NONE(""),
    CONNECTING_PLAYER("Connecting to the player…"),
    STARTING("Starting playback…"),
    ;
}

/**
 * Screen orientation while the player is open. Playback entry follows the
 * phone's held orientation (H18); the Rotate control flips between the two
 * so a viewer can watch portrait in one tap.
 */
enum class PlayerOrientation(val label: String) {
    LANDSCAPE("Landscape"),
    PORTRAIT("Portrait"),
    ;

    fun toggled(): PlayerOrientation = if (this == LANDSCAPE) PORTRAIT else LANDSCAPE
}

/**
 * The caption colours the subtitle sheet offers, in the order it shows them.
 *
 * WHY CHANNELS AND NOT A PAINT: one stored value has to reach two renderers that speak
 * different types — Media3's `CaptionStyleCompat` wants an `android.graphics.Color` int, the
 * Compose overlay wants a [androidx.compose.ui.graphics.Color] — and neither may invent the
 * value at the call site. The channels stay plain 0..255 integers so this file keeps no
 * dependency on a UI toolkit; `ui/theme/Color.kt` owns the single Compose conversion.
 *
 * WHY EXACTLY THESE FOUR: every one is bright enough to read against a busy picture with no
 * plate behind it, and the `textBackground` switch lets a viewer remove that plate. That is a
 * rule, not taste — `SubtitleStylePersistenceTest` fails if a colour dim enough to need a
 * plate is added.
 */
enum class SubtitleColor(val wireName: String, val label: String, val red: Int, val green: Int, val blue: Int) {
    WHITE("white", "White", 255, 255, 255),
    YELLOW("yellow", "Yellow", 255, 238, 122),
    CYAN("cyan", "Cyan", 137, 232, 255),
    PINK("pink", "Pink", 255, 154, 203),
    ;

    /** The same colour packed the way `CaptionStyleCompat` and `android.graphics.Color` take it. */
    val argb: Int get() = (OPAQUE shl 24) or (red shl 16) or (green shl 8) or blue

    companion object {
        private const val OPAQUE = 0xFF

        /**
         * A stored name back to a colour. Unknown, blank, or never-stored is the shipped
         * default, never a guess: a build that renames a chip leaves every viewer with readable
         * text rather than a half-applied style.
         */
        fun fromWire(name: String?): SubtitleColor =
            entries.firstOrNull { it.wireName == name?.trim()?.lowercase() } ?: WHITE
    }
}

/** The typeface the subtitle text renders in — the viewer's own, never the file's. */
enum class SubtitleFont(val wireName: String, val label: String) {
    DEFAULT("default", "Default"),
    SERIF("serif", "Serif"),
    MONOSPACE("monospace", "Monospace"),
    ;

    companion object {
        fun fromWire(name: String?): SubtitleFont =
            entries.firstOrNull { it.wireName == name?.trim()?.lowercase() } ?: DEFAULT
    }
}

/**
 * How the text stands off the picture. Outline is a true stroke on the native view and an
 * approximation on the custom overlay — Compose Text has no stroke, so the overlay draws the
 * same text twice, once offset in the plate colour and once in the text colour. That is
 * documented where it is drawn, not hidden.
 */
enum class SubtitleEdge(val wireName: String, val label: String) {
    NONE("none", "None"),
    OUTLINE("outline", "Outline"),
    SHADOW("shadow", "Shadow"),
    ;

    companion object {
        fun fromWire(name: String?): SubtitleEdge =
            entries.firstOrNull { it.wireName == name?.trim()?.lowercase() } ?: NONE
    }
}

/**
 * Subtitle presentation. [delayMs] is honoured on both render paths: the custom overlay
 * (SRT/VTT/ASS, parsed in-app) reads it directly, and native (embedded / Media3-parsed)
 * tracks are retimed by the decoder wrapper the playback service installs. Size/position/
 * style reach the native `SubtitleView` as before (PLAYER_SPEC §2.3).
 *
 * Everything here except [delayMs] is the viewer's own look and is persisted globally; the
 * offset is a correction to one title's muxing, so it is persisted per work instead
 * ([com.raddstream.app.data.local.TitleSyncPrefs]) and [withDelay] is what keeps a stored
 * reload from wiping it mid-film.
 */
data class SubtitleUiSettings(
    /** 50..200 %; applied as fractional text size for native and sp scale for the overlay. */
    val sizePercent: Int = 100,
    /** Positive = subtitles appear later (MX "subtitle sync"); both render paths. */
    val delayMs: Long = 0,
    /** Vertical gap from the bottom edge, fraction of video height (native + overlay). */
    val bottomFraction: Float = 0.05f,
    val bold: Boolean = true,
    val textBackground: Boolean = true,
    val colour: SubtitleColor = SubtitleColor.WHITE,
    val font: SubtitleFont = SubtitleFont.DEFAULT,
    val edge: SubtitleEdge = SubtitleEdge.NONE,
    /**
     * Render an embedded track with the file's own ASS styles instead of the viewer's look.
     * Off by default: a fansub style that draws dark text on a dark frame is unreadable
     * (Robo run 4), and the viewer's bright colour is the safe default. Turning it on hands
     * the native view back to Media3's parsed styles, sizes included.
     */
    val useEmbeddedStyles: Boolean = false,
) {
    fun clamped(): SubtitleUiSettings = copy(
        sizePercent = sizePercent.coerceIn(50, 200),
        delayMs = delayMs.coerceIn(-60_000, 60_000),
        bottomFraction = bottomFraction.coerceIn(0f, 0.4f),
    )

    /** This look wearing the offset the current viewing already dialled in. */
    fun withDelay(delay: Long): SubtitleUiSettings = copy(delayMs = delay)
}

/** One selectable audio/text track row in the track sheets. */
data class TrackUiOption(
    val id: String,
    val group: TrackGroup,
    val trackIndex: Int,
    val label: String,
    val language: String?,
    val supported: Boolean,
    val selected: Boolean,
)

/** Double-tap ripple feedback: which side, which delta, and a nonce to retrigger animation. */
data class RippleState(val zone: ScreenZone, val deltaMs: Long, val nonce: Long)

/** Transient "calibrate this pack" dialog state (cat_offsets learning). */
data class CalibrationState(val targetEpisode: Int, val warning: String?)

/**
 * Everything [com.raddstream.app.ui.screens.PlayerScreen] renders, in one snapshot.
 * Defaults describe the pre-connection state so the composable never needs null games.
 */
data class PlayerUiState(
    // service connection
    val connected: Boolean = false,
    val connectionError: String? = null,
    /**
     * PL-3: no network at load time (or when the service bind fails) — the screen shows
     * the offline card with Retry at once, not the 30-second deadline card.
     */
    val isOffline: Boolean = false,
    // transport
    val isPlaying: Boolean = false,
    val isBuffering: Boolean = false,
    /** P12 (round 2): a mid-playback rebuffer that has lasted 5 s. */
    val stuckBuffering: Boolean = false,
    val isEnded: Boolean = false,
    /** The ended episode has a numbered successor and autoplay-next is off: the ended overlay offers the Next Episode button instead of advancing. */
    val endedHasNextEpisode: Boolean = false,
    /**
     * PL-12: the next episode's title, number and still, for the end card's "Up next"
     * preview and the countdown card. Nulls when there is no next episode.
     */
    val nextEpisodeTitle: String? = null,
    val nextEpisodeSeason: Int? = null,
    val nextEpisodeEpisode: Int? = null,
    val nextEpisodePosterUrl: String? = null,
    /**
     * The autoplay-next countdown, in seconds — null when no countdown is
     * running. Session 123 (PL-1): an episode no longer advances the instant
     * it ends; the viewer gets ten seconds and a Cancel first. While this is
     * non-null the ended overlay shows the countdown, not the buttons.
     */
    val autoplayCountdownSeconds: Int? = null,
    /**
     * REA #1 (Netflix, Nov 2026): the post-play screen's "More to watch"
     * tiles — the server's related titles for the title that just ended.
     * Empty until the ended load returns (or fails, when it stays empty
     * and the row simply does not render): never a placeholder tile.
     */
    val postPlayPreviews: List<PostPlayPreview> = emptyList(),
    /** The A-B repeat segment (plan §5 step 14): the playhead loops back to A when it reaches B. Empty = no segment. */
    val abRepeat: AbRepeat = AbRepeat(),
    val positionMs: Long = 0,
    val bufferedMs: Long = 0,
    val durationMs: Long = 0,
    /**
     * F29 (Batch B): true when the current item is a live stream (Media3's
     * `isCurrentMediaItemLive` — the manifest's live window), NOT when the
     * duration happens to be unknown. A live HLS playlist can report a
     * finite DVR-window duration (Discover Pakistan: 2:00:12), so the old
     * `durationMs > 0` gate let a scrubber and a time row onto a stream
     * that cannot be scrubbed. Every seek surface asks this flag, never
     * the duration.
     */
    val isLive: Boolean = false,
    /**
     * PL-13 (7 Dec 2026): Media3's own verdict on the current item
     * (`isCurrentMediaItemSeekable`), published by the VM ticker. The
     * optimistic default is true — a VOD is seekable until Media3 says
     * otherwise — so the first frame's 200 ms ticker window behaves like
     * before. False for a tail-cued MKV: the player runs
     * FLAG_DISABLE_SEEK_FOR_CUES (PlayerExtractors, Salaar 2026-11-13),
     * so the extractor never reads the tail Cues and reports the media
     * unseekable — every seekTo is then a silent no-op, which is exactly
     * what the Final Destination device session showed on all four seek
     * paths at once (its Cues sit at byte 378,263,864 of 378,343,989).
     */
    val mediaSeekable: Boolean = true,
    val speed: Float = 1f,
    val boosting: Boolean = false,
    /** User's own volume; the sleep fade multiplies it (see [SleepTimer.volumeFactorFor]). */
    val userVolume: Float = 1f,
    /**
     * The persisted audio level, 0..2 ([AudioBoost]'s unit), multiplied into [userVolume]
     * by [AudioBoostUi.effectivePlayerGain]. Above 1.0 the excess goes to the
     * enhancement processor as software gain ([AudioBoostUi.splitGain]) —
     * since MX #8 the excess is applied, not a request: see
     * [AudioBoostUi.honestSummary].
     */
    val audioBoostLevel: Float = AudioBoost.BASELINE,
    /**
     * The equalizer state (MX idea #8): on/off, preset, and the five band
     * gains. Persisted in DataStore; the processor applies it live.
     */
    val eqState: EqState = EqState.DEFAULT,
    /**
     * The audio language in force, as the viewer spelled it — the stored pick, or the
     * region's default when never set (Desi: Hindi). Null only when the region has no
     * stance (East Asian): then the player's own pick stands.
     */
    val preferredAudioLanguage: String? = null,
    /**
     * The second audio language for the region, tried only after [preferredAudioLanguage]
     * misses (Desi: Urdu — one spoken language in these films, two track tags). Null
     * everywhere else.
     */
    val preferredAudioFallback: String? = null,
    /**
     * The subtitle language in force, as the viewer spelled it — the stored pick, or the
     * region's default when never set (Desi and East Asian: English). The literal "Off"
     * means no subtitles; null only when the region has no subtitle stance (International).
     */
    val preferredSubtitleLanguage: String? = null,
    /** The rung Auto is playing now; null when Auto is not armed (manual band or no ladder). */
    val autoQualityBand: String? = null,
    val frameRate: Float? = null,
    // lock + display
    val locked: Boolean = false,
    /**
     * MX #7 — Kids Lock: when on, the player starts locked on every new
     * episode, and unlocking asks for the PIN — the lock the kid cannot
     * open. The screen reads this to decide whether the unlock FAB's tap
     * needs the pad.
     */
    val kidsMode: Boolean = false,
    val aspect: AspectMode = AspectMode.FIT,
    /**
     * P10 (round 2): the two-finger pan while zoomed, as fractions of the
     * surface (±0.25 — the picture can be dragged, never lost off-screen).
     * Zero unless zoomed; leaving ZOOM resets it.
     */
    val videoPan: Offset = Offset.Zero,
    val orientation: PlayerOrientation = PlayerOrientation.LANDSCAPE,
    /** Immersive fullscreen (system bars hidden) or normal (system bars shown). */
    val fullscreen: Boolean = true,
    /** Ghost mode or the full MX chrome. Persisted, because nobody wants it reset per episode. */
    val viewMode: ViewMode = ViewMode.STANDARD,
    /**
     * MX idea #3: the video decoder the player is built with — hardware (the device's own
     * MediaCodec decoders) or software (the platform software decoders). The top-bar chip
     * shows this and toggles it; the service rebuilds the player from it. Persisted like
     * [viewMode], because a viewer who watches in software every night should not have to
     * re-tap it for every episode. An automatic failover to the other mode updates this
     * for the running service only — the persisted choice is untouched.
     */
    val decoderMode: DecoderMode = DecoderMode.HARDWARE,
    /**
     * Whether the operator's `feature_flags.pure_cinema` currently allows Ghost mode at all.
     * Mirrors the server board; the viewer's saved [viewMode] is left alone, so a switch that
     * comes back on restores the frame they last asked for instead of having overwritten it.
     */
    val pureCinemaAllowed: Boolean = true,
    /**
     * MX #9 — Cast: whether a receiver is discoverable on this network AND
     * the server's chromecast switch is on. The button is composed only
     * when this is true and the player is not locked — the framework hides
     * the button itself when the routes vanish, but the screen needs its
     * own answer so the MX #6 slim bar takes no slot at all when there is
     * nothing to cast to.
     */
    val castAvailable: Boolean = false,
    /** MX #9 — true while playback is on the receiver. */
    val isCasting: Boolean = false,
    /** MX #9 — the receiver's friendly name while casting, null otherwise. */
    val castDeviceName: String? = null,
    val audioOnly: Boolean = false,
    val stereoOnly: Boolean = false,
    // failover narration (§5: which print settled, why the others died)
    val bundle: PlaybackBundle? = null,
    /**
     * MX #4: the Skip Intro / Skip Recap window the playhead is inside
     * right now, derived by the ticker from `bundle.segments` + position
     * — and only when a jump target is known, so an open-ended window in
     * a file of unknown duration never shows a button that seeks nowhere.
     * Null the rest of the time: no segment, no button, never a guess.
     */
    val activeSkipSegment: MediaSegment? = null,
    /**
     * PL-3 (player polish): the Skip pill the viewer dismissed with its X.
     * Dismissing is a refusal, not a seek — the pill stays down while this
     * window is still the active one, and the ticker clears it the moment a
     * different window (or none) is active, so the next episode's intro
     * still offers its skip.
     */
    val dismissedSkipSegment: MediaSegment? = null,
    /**
     * PL-3 (player polish): the Next-episode pill the viewer dismissed with
     * its X. Same rule as the skip pill — it stays down for this last-30s
     * window, and the ticker clears it when the window closes, so seeking
     * back into the window offers it again.
     */
    val nextEpisodePillDismissed: Boolean = false,
    val activeRendition: PlaybackRendition? = null,
    val failoverLog: List<FailoverRecord> = emptyList(),
    val settledBanner: String? = null,
    val giveUp: Pair<String, HandoffWhy>? = null,
    // start deadline (§5 P5): milliseconds since the start clock armed (Media3 holds a URL),
    // published by the ticker — the deadline stage reads this one; the last measured
    // route-open → first-frame time, for the print sheet; and the latched 60 s give-up,
    // cleared by a retry, a dismiss, or a first frame.
    val startElapsedMs: Long = 0,
    // P-3: milliseconds since the current load was requested (Play press), published by
    // the ticker on every tick — the start notice's elapsed line counts from here, so the
    // resolve wait is counted too. Distinct from [startElapsedMs], which starts only once
    // Media3 holds a URL and would read 0 through the whole resolve.
    val startRequestElapsedMs: Long = 0,
    val lastFirstFrameMs: Long? = null,
    val deadlineGiveUp: Boolean = false,
    // resume prompt ("Playback interrupted! Resume from …?" MX dialog)
    val resumeOfferMs: Long? = null,
    val pendingResumeKey: String? = null,
    val pendingTitle: String? = null,
    /**
     * D-35 / D-37 / SC §3: the title's poster, year and cast, staged by the detail
     * screen alongside the sync scope. The loading state shows the poster, never a
     * black void; the TopBar subtitle prints year · quality · source, never the
     * title again; the pause strip shows the cast. Null/empty until staged — a
     * deep-linked playback honestly has no poster to show.
     */
    val posterUrl: String? = null,
    val titleYear: Int? = null,
    val castNames: List<String> = emptyList(),
    /**
     * PL-11: true when the playing scope is a series (a series-like work type, or an
     * episode number) — the "Next episode" and "Calibrate" More rows only exist then.
     */
    val isSeriesScope: Boolean = false,
    /** Data saver in force (Settings; default on) — the Quality sheet shows it next to Auto. */
    val dataSaver: Boolean = true,
    /**
     * Frame-audit P2 (29 Nov 2026): true when Data Saver capped Auto's
     * start band on mobile data (480p) — the Quality sheet says so, so
     * the viewer knows why playback began low instead of guessing. An
     * explicit start is never capped, so this is only ever Auto's pick.
     * Cleared the moment the viewer picks a rung by hand.
     */
    val dataSaverCappedStart: Boolean = false,
    /**
     * PL-10: the video's own aspect ratio (width / height) from onVideoSizeChanged —
     * PiP builds its params from this. Null until the first frame reports a size.
     */
    val videoAspectRatio: Float? = null,
    /** PL-10: auto-enter PiP on leaving the player while playing (Settings; default on for VOD). */
    val autoPip: Boolean = true,
    // tracks
    val audioTracks: List<TrackUiOption> = emptyList(),
    val subtitleTracks: List<TrackUiOption> = emptyList(),
    /**
     * G7: the bundle's own overlay subtitle tracks (SRT/VTT/ASS), one row
     * per language — the Captions menu over the tracks Media3 cannot list,
     * because they ride our overlay instead of the MediaItem. A pick here
     * swaps the overlay file; it never rebuilds the media item.
     */
    val bundleSubtitleTracks: List<BundleSubtitleOption> = emptyList(),
    val selectedAudioId: String? = null,
    val selectedSubtitleId: String? = null,
    val subtitle: SubtitleUiSettings = SubtitleUiSettings(),
    /** REA #3: the audio sync offset in milliseconds; positive = sound later than the picture. */
    val audioDelayMs: Long = 0,
    /** Label of the external SRT/VTT file currently rendered by the Compose overlay. */
    val customSubtitleLoaded: String? = null,
    /** External subtitles handed to Media3 natively (exotic formats). */
    val nativeExternals: List<ExternalSubtitle> = emptyList(),
    // tools
    val sleep: SleepTimerState = SleepTimerState(),
    val calibration: CalibrationState? = null,
    val ripple: RippleState? = null,
    // sheet visibility flags (kept here so every entry point funnels through the VM)
    val speedSheetVisible: Boolean = false,
    val tracksSheetVisible: Boolean = false,
    val subtitleSheetVisible: Boolean = false,
    val subtitleOffsetSheetVisible: Boolean = false,
    val printSheetVisible: Boolean = false,
    val sleepSheetVisible: Boolean = false,
    val playFromDialogVisible: Boolean = false,
    val qualitySheetVisible: Boolean = false,
    val moreSheetVisible: Boolean = false,
    val eqSheetVisible: Boolean = false,
    /**
     * The rungs the CURRENT scope offers, staged by the detail screen and read back through
     * [PlayerSessionStore.peekAutoLadder]: band + handle + caption only. Empty for a
     * deep-linked playback, which honestly has no ladder to offer.
     */
    val qualityRungs: List<LadderRung> = emptyList(),
    /** The rung playback was launched on; null until a ladder is armed. */
    val qualityBand: String? = null,
    /** True while Auto owns the choice; a hand-picked rung sets this false. */
    val qualityAuto: Boolean = false,
    /**
     * A1 (9 Dec 2026): the height (px) of the video variant actually
     * playing, read from the selected video Format on each tracks report —
     * the rung names the source, this names the variant inside its master.
     * Null until the first tracks report.
     */
    val playingVideoHeight: Int? = null,
    /** A1: the bitrate (bps) of the video variant actually playing; null until the first tracks report. */
    val playingVideoBitrate: Int? = null,
    // signature feature (watching → keeping)
    val keep: KeepUiState = KeepUiState.Unavailable,
    val keepRequested: Boolean = false,
) {
    /** MX behaviour: the lock button also disables every seek path. A live stream has no seek path at all. */
    val seekEnabled: Boolean get() = !locked && !isLive && mediaSeekable

    /**
     * Ghost mode. Every chrome decision in the screen asks this one question instead of
     * comparing the enum at four call sites — the pause scrim, the centre play button and
     * the full-width bars are the three things it switches off, and the edge strip plus the
     * two-finger rewind are the two things it switches on.
     *
     * The answer is the viewer's choice ANDed with the operator's switch: with
     * `pure_cinema` off, no frame of this app hides its controls, whatever a stale DataStore
     * value says. Deriving it here rather than sanitising [viewMode] is what keeps the
     * viewer's own preference intact for the moment the switch flips back.
     */
    val pureCinema: Boolean get() = pureCinemaAllowed && viewMode == ViewMode.PURE_CINEMA

    /**
     * The one question the screen asks to decide whether it owes the viewer a "coming right
     * up" notice. Every card that already explains itself wins over this, and once the file
     * is loaded (`durationMs` known) the notice has nothing left to say — a stall then is
     * buffering, and a silence is the viewer's own pause.
     */
    val startPhase: StartPhase
        get() = when {
            isOffline -> StartPhase.NONE
            connectionError != null -> StartPhase.NONE
            giveUp != null -> StartPhase.NONE
            resumeOfferMs != null -> StartPhase.NONE
            isPlaying -> StartPhase.NONE
            isEnded -> StartPhase.NONE
            lastFirstFrameMs != null -> StartPhase.NONE
            isLive -> StartPhase.NONE
            !connected -> StartPhase.CONNECTING_PLAYER
            durationMs == 0L -> StartPhase.STARTING
            else -> StartPhase.NONE
        }

    /**
     * Which moment of the start budget the screen is in. The phase decides whether a start
     * is happening at all; the elapsed time decides what the viewer is owed while it does.
     * A latched deadline outranks both, so the give-up card — not the notice — owns the
     * screen at sixty seconds.
     */
    val startDeadlineStage: StartDeadlineStage
        get() = when {
            deadlineGiveUp -> StartDeadlineStage.GIVE_UP
            startPhase == StartPhase.NONE -> StartDeadlineStage.SILENT
            else -> StartDeadline.stage(startElapsedMs, firstFrame = false)
        }

    /**
     * The next print the viewer can jump to without waiting for the staged failover: the
     * next rank after the one being tried — never a rank behind it, because the machine
     * only moves forward past a print it already failed — and, for a bundle with only one
     * print, that print's own silent runner-ups. Null means there is nothing left to try,
     * so no button is ever offered for it.
     */
    val nextPrintHandle: String?
        get() {
            val renditions = bundle?.renditions.orEmpty()
                .filter { !it.playback.playUrl.isNullOrBlank() }
            val activeRank = activeRendition?.rank ?: 0
            val next = renditions.firstOrNull { it.rank > activeRank }
            val handle = next?.playback?.streamId?.trim()?.takeIf { it.isNotBlank() }
            if (handle != null) return handle
            val backups = activeRendition?.playback?.backupStreamIds
                ?: renditions.firstOrNull()?.playback?.backupStreamIds
            return backups.orEmpty().firstOrNull { it.isNotBlank() }
        }

    /** Whether "Try another print" has anywhere honest to go. */
    val canTryAnotherPrint: Boolean get() = nextPrintHandle != null

    /**
     * This snapshot as the audio-language policy needs it: the same rows without the
     * Media3 `TrackGroup`, so the decision is a plain Kotlin list a JVM test can build.
     */
    fun audioTrackRows(): List<AudioTrackRow> =
        audioTracks.map { AudioTrackRow(it.id, it.language, it.label, it.selected, it.supported) }

    /**
     * The text tracks in the shape the subtitle-language policy consumes — the same row type
     * as [audioTrackRows], because what a language decision reads is a tag and a label, not
     * a renderer.
     */
    fun subtitleTrackRows(): List<AudioTrackRow> =
        subtitleTracks.map { AudioTrackRow(it.id, it.language, it.label, it.selected, it.supported) }

    /** Whether the cycle-audio affordance would change the sound (two playable tracks). */
    val canCycleAudio: Boolean get() = AudioTrackPolicy.canCycle(audioTrackRows())

    /**
     * The band to print on the quality control: while Auto is armed the director's live rung
     * is the truth (it may have moved on throughput), a hand-picked rung is the user's own
     * decision and never gets second-guessed by an estimate.
     */
    val qualityLabel: String
        get() = (if (qualityAuto) autoQualityBand ?: qualityBand else qualityBand)
            ?.uppercase() ?: "Auto"

    /** A switch is only honest when the scope actually offers more than one rung. */
    val canSwitchQuality: Boolean get() = qualityRungs.size > 1
}

/** P10 (round 2): the farthest a zoomed picture may be panned, as a fraction of the surface. */
const val MAX_VIDEO_PAN_FRACTION = 0.25f

/**
 * P10 (round 2): clamp a two-finger pan to [MAX_VIDEO_PAN_FRACTION] on
 * each axis, so a zoomed picture can be dragged but never lost
 * off-screen. The pan is a fraction of the surface, not pixels — the
 * surface size is the composable's, not the ViewModel's.
 */
fun clampVideoPan(pan: Offset): Offset = Offset(
    x = pan.x.coerceIn(-MAX_VIDEO_PAN_FRACTION, MAX_VIDEO_PAN_FRACTION),
    y = pan.y.coerceIn(-MAX_VIDEO_PAN_FRACTION, MAX_VIDEO_PAN_FRACTION),
)
