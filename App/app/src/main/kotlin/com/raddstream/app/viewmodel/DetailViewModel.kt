package com.raddstream.app.viewmodel

import android.content.ComponentName
import android.content.Context
import android.os.StatFs
import android.os.SystemClock
import android.util.Log
import androidx.annotation.OptIn
import androidx.core.content.ContextCompat
import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import androidx.media3.common.util.UnstableApi
import androidx.media3.session.MediaController
import androidx.media3.session.SessionToken
import com.raddstream.app.brand.Brand
import com.raddstream.app.data.DeviceIdentity
import com.raddstream.app.data.PreferredPrintStore
import com.raddstream.app.data.ServerSettingsRepository
import com.raddstream.app.data.UserRegion
import com.raddstream.app.data.cache.CacheCoordinator
import com.raddstream.app.data.cache.ConnectivityProbe
import com.raddstream.app.data.cache.KeepIdentity
import com.raddstream.app.data.cache.NetworkClass
import com.raddstream.app.data.cache.ReuseDecision
import com.raddstream.app.data.cache.SmartDownloadAdoption
import com.raddstream.app.data.downloads.DeviceDownload
import com.raddstream.app.data.downloads.DeviceDownloadResult
import com.raddstream.app.data.downloads.DeviceDownloadState
import com.raddstream.app.data.downloads.DeviceDownloadsRepository
import com.raddstream.app.data.downloads.DeviceResumeOutcome
import com.raddstream.app.data.downloads.DownloadSpeed
import com.raddstream.app.data.local.SyncedProgressDao
import com.raddstream.app.data.local.WatchHistoryDao
import com.raddstream.app.data.local.WatchHistoryEntity
import com.raddstream.app.diagnostics.DiagnosticsBus
import com.raddstream.app.diagnostics.PostHealthOutcome
import com.raddstream.app.images.ImageSizingPolicy
import com.raddstream.app.network.ApiOutcome
import com.raddstream.app.network.ApiProvider
import com.raddstream.app.network.apiFailureCause
import com.raddstream.app.network.classifyApiCall
import com.raddstream.app.network.friendlyNetworkError
import com.raddstream.app.network.models.LinkState
import com.raddstream.app.network.models.Post
import com.raddstream.app.network.models.PostDetail
import com.raddstream.app.network.models.StreamResponse
import com.raddstream.app.network.models.parseCastNames
import com.raddstream.app.network.streamRedirectUrl
import com.raddstream.app.network.withVipPass
import com.raddstream.app.player.AdoptRequest
import com.raddstream.app.player.CacheAffordance
import com.raddstream.app.player.CacheEngineHolder
import com.raddstream.app.player.CacheSessionKey
import com.raddstream.app.player.CastAvailabilityTracker
import com.raddstream.app.player.DataSaver
import com.raddstream.app.player.KeepResult
import com.raddstream.app.player.LadderForScope
import com.raddstream.app.player.LadderRung
import com.raddstream.app.player.PlaybackInfo
import com.raddstream.app.player.PlaybackService
import com.raddstream.app.player.PlayerSessionStore
import com.raddstream.app.player.PreviewRequest
import com.raddstream.app.player.QualityLadder
import com.raddstream.app.player.QualityOption
import com.raddstream.app.player.SubtitleTrackInfo
import com.raddstream.app.player.recipe.MintedRecipe
import com.raddstream.app.player.recipe.RecipePlan
import com.raddstream.app.player.recipe.RecipeReporter
import com.raddstream.app.player.recipe.RecipeRunner
import com.raddstream.app.repository.CatalogRepository
import com.raddstream.app.repository.FavoritesRepository
import com.raddstream.app.repository.FollowedSeriesRepository
import com.raddstream.app.repository.TitleFeedbackRepository
import com.raddstream.app.repository.V2DetailResult
import com.raddstream.app.repository.V2PlayResult
import com.raddstream.app.sync.SyncAccountRepository
import com.raddstream.app.ui.components.UserWords
import com.raddstream.app.ui.navigation.Screen
import dagger.hilt.android.lifecycle.HiltViewModel
import dagger.hilt.android.qualifiers.ApplicationContext
import javax.inject.Inject
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull

data class DetailUiState(
    val post: PostDetail? = null,
    /**
     * F9 (Batch B): the list row this detail was opened from, when the
     * detail call itself failed. The error screen names the title and shows
     * its poster from this row instead of a bare "Couldn't load this
     * title" — the row is the server's own, minutes old, and it is never a
     * substitute for the detail: no Play, no prints, only the name and the
     * way back. Null when the row was never in this process's cache (a
     * deep link, or a cold start straight to detail).
     */
    val fallbackPost: Post? = null,
    /**
     * Feel-instant S4: the title this screen was opened from, as a detail
     * — painted the moment the tap lands, before any network call. The
     * header (title, poster, year, type) is real content from the list
     * row the viewer just saw; only the body (links, prints, episodes)
     * skeletons until the fetch lands. Cleared when the real detail
     * arrives; kept when the fetch fails, so the error branch still has
     * its header through [fallbackPost].
     */
    val optimisticDetail: PostDetail? = null,
    val layout: ReleaseLayout? = null,
    /**
     * Detail redesign (Nov 2026): Cast lives on this page now, not in the
     * player — the icon shows only when a receiver is actually found AND
     * the server's chromecast switch is on, the same two facts the player
     * gated its button on. Most viewers (no TV nearby) never see it at
     * all, which is the whole point of the move. Pure via
     * [castAvailableFor] so a test can pin the gate without a ViewModel.
     */
    val castAvailable: Boolean = false,
    /**
     * P2 cast (Nov 2026): the cast row's photos, name → TMDb w185 photo
     * URL. A name mapped to null has no photo (no TMDb match, or no
     * profile photo) and renders an initials circle; a name absent from
     * the map has not resolved yet and renders initials too. Empty until
     * [loadCastPhotos] runs after a detail load — a 503 while resolving
     * leaves entries absent, never an error state on this page.
     */
    val castPhotos: Map<String, String?> = emptyMap(),
    val isLoading: Boolean = true,
    val isFavorite: Boolean = false,
    /**
     * E2 slice 2: the "Notify me" bell. True when this work's handle is on
     * the follow list — the daily worker then watches it for a newer
     * season/episode. False for a title with no handle: the bell is hidden
     * there, because a follow with nothing to name the work by could never
     * be checked.
     */
    val isFollowed: Boolean = false,
    /**
     * REA #2 (Netflix, Nov 2026): this title's thumbs vote, 1 (liked),
     * -1 (disliked), 0 (no opinion) — the Detail row's Like/Dislike
     * state, observed from [TitleFeedbackRepository]. A vote feeds the
     * "For you" ranker on the next Home load; it never changes this page.
     */
    val titleThumb: Int = 0,
    /**
     * REA #2: the "97% Match" for this title from the "For you" row on
     * screen ([MatchScoreStore]), or null when no row scored it — a
     * Detail opened from Search, or a cold start straight here, paints
     * no %. Read once when the detail lands; a Home recompute while
     * this page is open does not rewrite it.
     */
    val matchPercent: Int? = null,
    val error: String? = null,
    /**
     * MX #7 — Kids Lock: when on, this detail shows only kid-appropriate
     * titles — the ViewModel refuses the rest (see [DetailViewModel]) and
     * the screen renders the blocked branch instead of the title.
     */
    val kidsMode: Boolean = false,
    /**
     * MX #7 — Kids Lock: true when the loaded title is not kid-appropriate.
     * The screen shows "Not available in Kids Mode" with a way back — no
     * title, no poster, no Play, no retry.
     */
    val kidsBlocked: Boolean = false,
    val actionMessage: String? = null,
    /**
     * Frame-audit D1 (29 Nov 2026): the live download banner for a
     * download this Detail started — real bytes / percent / ETA while it
     * moves, "Downloaded ✓" when it lands, gone 4 s later. Null when
     * nothing this screen started is downloading. It renders as a dark
     * in-flow card under the action buttons — never a snackbar, never
     * covering list rows.
     */
    val downloadBanner: DownloadBannerState? = null,
    /**
     * Spacious progress lane (7 Dec 2026): the active download for
     * THIS title, from the same ledger the Downloads screen reads —
     * bytes, percent, state (downloading / queued / paused / failed /
     * partial), never a fake animation. Null when nothing for this
     * title is moving: a landed file is the button's own "✓
     * Downloaded" state, not a progress row, and a title with no
     * download shows no progress UI at all. Published by
     * [DetailViewModel.publishDownloadProgress] from the ledger
     * collector, throttled to ~100 ms between percent updates so the
     * UI never thrashes on chunk ticks.
     */
    val downloadProgress: DetailDownloadProgress? = null,
    /**
     * Spacious progress lane: the same ledger rows keyed by handle, so
     * the quality sheet's per-rung rows can show their own rung's
     * progress from the same source. A READY row rides along here (a
     * rung already on the device shows its check); [downloadProgress]
     * never carries one.
     */
    val downloadProgressByHandle: Map<String, DetailDownloadProgress> = emptyMap(),
    /** One row per quality band, as the server collapsed them. Empty until it has any. */
    val ladder: LadderForScope = LadderForScope.EMPTY,
    /**
     * The viewer's regional-dub preference ([UserRegion]), mirrored so the
     * quality card can lead with the viewer's own audio (audit #32).
     * [UserRegion.DEFAULT] until DataStore answers.
     */
    val region: String = UserRegion.DEFAULT,
    /** The ladder is always the whole work's now: the per-episode quality
     * cards left with the episode rows (detail redesign, Nov 2026), and a
     * series picks its picture in the player. The per-episode ladder for
     * in-player switching is resolved on demand instead — see
     * [DetailViewModel.ladderForEpisode] (2-button detail, P1 fix). */
    /** null / [LadderForScope.AUTO] = let the ladder's own pointer choose the rung. */
    val selectedBand: String? = LadderForScope.AUTO,
    /**
     * Season quality switch (Dec 2026): the band this viewer picked
     * for ONE episode (from its row chip or its play sheet), keyed by
     * (season, episode). An episode's own pick outranks the
     * whole-work [selectedBand]; Auto clears it (back to the work
     * pick). Only the pick is stored — the ladder decides whether it
     * still names a playable rung on that episode.
     */
    val episodeBandPrefs: Map<Pair<Int, Int>, String> = emptyMap(),
    /**
     * APP-02 (Phase 4): the selector's chips, as playable options in
     * ladder order — one per verified-active band (locked bands included;
     * dead bands and provider pages omitted). Empty until the ladder
     * lands, and empty when the title has no playable qualities — then
     * the selector hides itself. Published by
     * [DetailViewModel.publishPrimaryActions] from the same scope Play
     * uses, so the chips and the tap can never disagree.
     */
    val qualityOptions: List<QualityOption> = emptyList(),
    /** APP-02: the bands among [qualityOptions] this viewer may not take — greyed with a lock, never hidden. */
    val lockedQualityBands: Set<String> = emptySet(),
    /** The ledger's answer, mirrored so the quality gate and its upsell read one fact. */
    val vip: Boolean = false,
    /** True when this title has 4K/1080p sources that the current viewer cannot play. */
    val premiumSourcesLocked: Boolean = false,
    /**
     * Why this title cannot be played, in the viewer's own words — null
     * when it can. The detail page paints this instead of a bare "not
     * available": no sources at all, only VIP copies, or no working
     * source. Computed in [DetailViewModel.publishViewerContent] from
     * the ungated layout and the gated one, so it follows entitlement
     * changes without a reload.
     */
    val deadEndReason: String? = null,
    /**
     * Detail review (Nov 2026, P1): the dead end's Download target — the
     * best-ranked print this viewer may actually keep (see
     * [deadEndKeepPrint]). Null when no print qualifies, so the button
     * disables instead of offering a download that cannot start.
     * Computed in [DetailViewModel.publishViewerContent] beside
     * [deadEndReason], so the two can never disagree.
     */
    val deadEndKeepPrint: RankedPrint? = null,
    /**
     * Handles of downloads already on this device (READY rows only),
     * so an episode row can say it is downloaded without asking the
     * store on every frame. A handle is the stream id a print or rung
     * keeps by — the same string [DeviceDownload.handle] carries.
     */
    val downloadedHandles: Set<String> = emptySet(),
    /**
     * Detail review (Nov 2026, P1): handles of downloads moving on this
     * device right now (QUEUED or DOWNLOADING rows), so an episode row
     * can say "Downloading" while its keep runs — a PAUSED row is not
     * moving, so it stays unmarked. Same handle shape as
     * [downloadedHandles], collected in the same pass.
     */
    val downloadingHandles: Set<String> = emptySet(),
    /** The latest scope this device stopped in, if any — the Resume button. */
    val resume: ResumePoint? = null,
    /** True when the Resume button has a print to play; false shows plain Play. */
    val resumePlayable: Boolean = false,
    /**
     * True once the resume lookup has answered — including "never watched".
     * Session 123 (DE-1): `resume` being null is ambiguous (not loaded yet,
     * or never watched), and autoplay must not decide until it knows which.
     * False until [loadResume] settles, on every path out of it.
     */
    val resumeLoaded: Boolean = false,
    /** Per-episode progress, keyed by (season, episode) — the marks on episode rows. */
    val episodeProgress: Map<Pair<Int, Int>, EpisodeProgress> = emptyMap(),
    /**
     * What this viewer can actually watch of this title, as a pill.
     * "VIP" for a VIP viewer or a title whose better copies need VIP,
     * "Free · up to X" for a free viewer with nothing locked, null when
     * the title has no prints at all — then "no playable releases" says
     * it instead — and null when the gate is off, because everything is
     * included and there is nothing to flag.
     */
    val includedPill: String? = null,
    /**
     * 2-button detail (Nov 2026): the open quality sheet, or null when
     * closed. DOWNLOAD still opens one (choosing a file to save needs a
     * choice); APP-02 (Phase 4) added the selector chips above the
     * buttons and a BROWSE sheet that only picks a band, so the PLAY
     * sheet is no longer opened from this page. The two buttons never
     * ask twice.
     */
    val qualitySheet: QualitySheetState? = null,
    /**
     * HLS-to-file (9 Dec 2026): the HLS keep awaiting the viewer's own choice — "Keep in
     * app" (the engine keep, as before) or "Save as file" (a real `.mp4`/`.ts` file in
     * Movies/RaddStream). Set only when a direct download tap resolved to a genuine
     * playlist with no file runner-up; null in every other state, so the choice sheet
     * never appears unasked. The keep itself is unchanged until the viewer picks.
     */
    val hlsDownloadChoice: PendingKeep? = null,
    /**
     * 2-button detail (Nov 2026): true between a Play tap and the player
     * opening (or a plain failure message). The second tap is ignored
     * while it is true, and the button reads "Starting…".
     */
    val playStarting: Boolean = false,
    /**
     * DT-1 (round 2): determinate resolve progress for the Play button —
     * the fraction [PlayResolveStage] published (0.20 preparing, 0.55
     * finding the best copy, 0.85 starting playback), or null when no
     * Play tap is in flight. Stage fractions only — never a timer, never
     * faked: a stage publishes only after it actually completed.
     */
    val playProgress: Float? = null,
    /** DT-1: the stage's plain-words label, painted on the Play button while it resolves. */
    val playStage: String? = null,
    /**
     * DT-3 (round 2): the season the Detail page's episode row shows.
     * Defaults to the next episode's season (see [defaultEpisodeRowSeason]);
     * a chip tap overrides it until the title reloads.
     */
    val episodeRowSeason: Int? = null,
    /** DT-3: the next episode to watch, for the episode row's "next" mark. */
    val nextEpisode: Pair<Int, Int>? = null,
    /**
     * 2-button detail (Nov 2026): the local file for each downloaded
     * handle (READY rows with a localUri), so a "✓ Downloaded" button
     * can play the saved file instead of starting a new download.
     */
    val downloadedLocalUris: Map<String, String> = emptyMap(),
    /**
     * 2-button detail (Nov 2026): the two buttons, computed in
     * [DetailViewModel.publishPrimaryActions] from the same state the
     * decision tree reads — so the label, the enabled state and what
     * the tap does can never disagree.
     */
    val playLabel: String = "Play",
    val playEnabled: Boolean = false,
    /** The plain line under Play: why it is greyed, or where it will play. */
    val playHint: String? = null,
    /**
     * Audit Detail #1 (Nov 2026): the Video row's value — the picked
     * band, or what Auto reaches. Null when this title has no playable
     * qualities to choose from, so the row hides. Computed in
     * [DetailViewModel.publishPrimaryActions] from the same scope Play
     * reads, so the row and the tap can never disagree.
     */
    val videoQualityText: String? = null,
    val downloadLabel: String = "Download",
    val downloadEnabled: Boolean = false,
    /** The plain line under Download: why it is greyed, or what it will save. */
    val downloadHint: String? = null,
    /**
     * Verified-only downloads (Dec 2026): the prepare verdict for this
     * title — [DownloadPrepareState.NotStarted] until the detail load
     * fires it, Loading while it is in flight, Ready with the verified
     * qualities, None when nothing verified. The Download button's
     * label/enabled state are computed from this in
     * [DetailViewModel.publishPrimaryActions]; the picker builds its
     * rows from the Ready qualities only.
     */
    val downloadPrepare: DownloadPrepareState = DownloadPrepareState.NotStarted,
    /**
     * 2-button detail (Nov 2026): the local file the Download button
     * plays when it reads "✓ Downloaded" — null when nothing for this
     * title is on the device yet.
     */
    val downloadedUri: String? = null,
    /**
     * 2-button detail (Nov 2026): the snackbar's action button — the
     * label on it, and what it does. Null = no action. The download
     * snackbar's "See downloads" / "Free space" both land on the
     * Downloads screen; nothing ever auto-navigates away from detail.
     */
    val snackbarActionLabel: String? = null,
    val snackbarAction: SnackbarAction? = null,
    /**
     * The viewer's own Wi-Fi-only downloads switch, mirrored so the keep
     * confirm can say "Wi-Fi only" only when it is actually on. On by
     * default, like the switch itself — a viewer who turned it off must
     * never read a line that claims the download waits for Wi-Fi.
     */
    val wifiOnlyDownloads: Boolean = true,
    val isReportingIssue: Boolean = false,
    /** F18: related titles from GET /api/v1/related, excluding the active work. */
    val similarTitles: List<Post> = emptyList(),
    val similarLoading: Boolean = false,
    /**
     * Diagnostics overhaul (2026-11-29): why the similar rail is empty
     * AFTER its load finished — the short human cause ("timed out",
     * "connection broke"), or null when the rail loaded (titles or
     * genuinely none). A failed rail must never read as "no similar
     * titles": the cause is the difference, and the screen offers a
     * retry for it. Set only from [loadSimilarTitles]'s failure path.
     */
    val similarLoadCause: String? = null,
)

/**
 * A download about to start. The size comes from the one metadata ask
 * that also decides which download system owns the copy, so the start
 * never guesses it; null means the server did not name a size, and the
 * download proceeds without one. 2-button detail (Nov 2026): the sheet
 * row is the confirmation, so nothing waits on this any more — keep()
 * hands it straight to the starter.
 *
 * Public because it is part of the public [DetailUiState] shape: a
 * public state class cannot expose an internal type, and neither can
 * its own `target` — so [KeepTarget] is public too.
 */

data class PendingKeep(
    val handle: String,
    val printLabel: String,
    val title: String,
    val sizeBytes: Long?,
    val resumable: Boolean,
    val target: KeepTarget,
    /**
     * D10: the detail post's own poster URL, so a device-file download
     * carries real art to its Downloads row instead of the initials tile.
     * Null when the detail never loaded one — the tile stands in, never
     * a fetched or invented poster.
     */
    val posterUrl: String? = null,
    /**
     * 3 Dec 2026 (inventory 1-21): the rung's runner-up handles that were
     * not yet tried, for the device-file path's retry failover — a retry
     * after a transport stall fails over to the next copy for this quality
     * instead of re-trying the same stalled one. Empty when the primary
     * handle is the only copy, or when the keep went to the engine (which
     * has no backup failover).
     */
    val backupHandles: List<String> = emptyList(),
    /**
     * Verified-only downloads (Dec 2026): the server's own sanitized
     * filename for this copy, from POST /api/v2/download/prepare — the
     * device-file path uses it verbatim, never rebuilt from the title +
     * label. Null for every keep that did not come from a prepare
     * answer, which keeps the old derived name.
     */
    val fileName: String? = null,
    /**
     * 7 Dec 2026 (flaky failed-load retry, Defect C): the picked band
     * ("720p") this keep was chosen for — the enqueue's same-quality
     * substitution check reads it. Null when the keep never named one.
     */
    val band: String? = null,
    /**
     * Reuse-proven-play-link (Dec 2026): the resolved descriptor of
     * this keep's handle — fetched by the keep's own metadata ask, or
     * built from the player's own values for the handle it streams
     * now. The enqueue reuses it instead of asking again: one tap
     * costs one ask. Null when no descriptor was fetched, which keeps
     * the old ask inside the enqueue.
     */
    val meta: StreamResponse? = null,
    /**
     * HLS-to-file (9 Dec 2026): the per-stream headers for this keep's fetches — the
     * playing rung's own `PlaybackInfo.httpHeaders`, when this keep came from the
     * playing fast path (the fix #1 seam: the same source #1 wires into playback).
     * Empty for a keep that resolved fresh: its descriptor carries no headers until
     * #1 lands, and the fetches send User-Agent only, exactly like the single path.
     * Never logged, never shown.
     */
    val httpHeaders: Map<String, String> = emptyMap(),
)

/**
 * Frame-audit D1 (29 Nov 2026): one live download banner — the text the
 * Detail screen renders under the action buttons, the progress share
 * (null while the total is unknown), and whether the file has landed.
 * [handle] is the download it tracks, so the auto-dismiss only clears
 * the banner for the download that completed.
 */
data class DownloadBannerState(
    val text: String,
    val progress: Float?,
    val isComplete: Boolean,
    val handle: String,
)

/** One episode inside a season download: its best keepable copy. */
data class SeasonKeepItem(
    val handle: String,
    val printLabel: String,
    val title: String,
    val sizeBytes: Long?,
    /**
     * Defect C (8 Dec 2026): the best print's other copies — the same
     * rung's runner-ups — so a season episode fails over and switches
     * to a resumable copy exactly like a single download does. Before
     * this field a season episode enqueued with no backups at all, so a
     * transport stall re-tried the same stalled copy and a
     * non-resumable copy restarted from zero forever.
     */
    val backupHandles: List<String> = emptyList(),
    /**
     * Defect C (8 Dec 2026): the quality band the episode was planned
     * for — the best print's resolution — so a resume can tell a
     * same-quality substitution from a quality change. It is stored on
     * the download row as its band (see DeviceDownloadEntity.band).
     */
    val band: String? = null,
)

/**
 * A whole season waiting for the viewer's Confirm. The size is the sum
 * of the episode sizes the server actually named — null when none of
 * them named one, so the dialog says "Size unknown" instead of
 * inventing a total. [lockedCount] is how many episodes of the season
 * this viewer may not keep (VIP-only copies); the dialog names them so
 * a season that downloads 8 of 10 episodes never reads as 10 of 10.
 */
data class PendingSeasonKeep(
    val seasonNumber: Int,
    val items: List<SeasonKeepItem>,
    val lockedCount: Int,
    val totalSizeBytes: Long?,
)

/**
 * Why a title cannot be played, in the viewer's own words — null when
 * it can. The answers, in order: the catalog holds nothing for
 * this title at all; it holds only VIP versions; it holds versions but none
 * this viewer may take; or it holds versions that cannot play, with a
 * download still on the table when at least one of them is keepable.
 * Pure so a test can pin every branch without a ViewModel.
 *
 * Diagnostics overhaul (2026-11-29, Revyl retest build 2329): [loadFailure]
 * is the transient failure this load already survived (a timed-out or
 * broken detail attempt that a retry then answered with zero releases).
 * A detail that loaded cleanly with zero releases is genuinely empty —
 * "No versions for this title yet.", unchanged. A detail whose load
 * fought the network to get here says so instead, and the screen's
 * existing Try again is the recovery: the zero-release answer arrived
 * over a degraded load and is worth re-asking for. A NO_DATA load
 * failure is not transient — it IS the genuine-empty answer — so it
 * keeps the plain sentence.
 */
internal fun deadEndReasonFor(
    hasReleases: Boolean,
    gatedHasPrints: Boolean,
    gatedPlayable: Boolean,
    gatedKeepable: Boolean,
    premiumLocked: Boolean,
    loadFailure: ApiOutcome? = null,
): String? = when {
    !hasReleases && loadFailure != null && loadFailure != ApiOutcome.NO_DATA -> when (loadFailure) {
        ApiOutcome.TIMEOUT -> "No versions loaded — the catalog timed out. Try again."
        ApiOutcome.NETWORK_ERROR -> "No versions loaded — the catalog couldn't be reached. Try again."
        ApiOutcome.SERVER_ERROR -> "No versions loaded — the catalog is having trouble. Try again."
        ApiOutcome.SLOW -> "No versions loaded — the catalog was too slow. Try again."
        else -> "No versions for this title yet."
    }
    !hasReleases -> "No versions for this title yet."
    !gatedHasPrints && premiumLocked -> "Only VIP versions exist for this title."
    !gatedHasPrints -> "No versions available for this title right now."
    !gatedPlayable && gatedKeepable -> "No working versions right now — download is available."
    !gatedPlayable -> "No working versions right now."
    else -> null
}

/**
 * Chunk 2 (2026-11-29, D-GAP-1 + D-GAP-4): the dedupe key for one
 * post-health record — the post id plus the cause that was recorded.
 * A dead end (or a rail failure) is a STATE, not an event: the ViewModel
 * re-publishes it on every refresh, every rotation, every re-open, and
 * without this the same dead end would count once per publish. Returns
 * the key to record (and to remember as the last recorded key), or null
 * when there is nothing to record — no cause, no post id, or the exact
 * same key as last time. A CHANGED cause re-records: a post that first
 * timed out and then came back with no versions is two different
 * failures, not one. Pure so DetailDeadEndReasonTest pins it.
 */
internal fun postHealthRecordKey(
    postId: Int,
    cause: String?,
    lastRecordedKey: String?,
): String? {
    if (postId <= 0 || cause.isNullOrBlank()) return null
    val key = "$postId|$cause"
    return if (key == lastRecordedKey) null else key
}

/**
 * Detail review (Nov 2026, P1): the dead end's Download target — the
 * best-ranked print this viewer may actually keep. The gate must allow
 * its resolution (the same 3-arg check [seasonKeepPlan] applies) and it
 * must carry a keepable link (a real file, not a provider page — the
 * same [RankedLink.keepable] the dead-end reason counts). The
 * best-ranked print is not the answer: on a gated title it can be a 4K
 * copy this viewer may not keep, while a 720p copy below it keeps fine.
 * Null when no print qualifies, so the button disables. Pure so
 * DetailDeadEndReasonTest pins it.
 */
internal fun deadEndKeepPrint(
    prints: List<RankedPrint>,
    premiumAccess: Boolean,
    freeQualityCap: String,
): RankedPrint? = prints
    .filter { VipQualityGate.allowsResolution(it.resolution, premiumAccess, freeQualityCap) }
    .filter { print -> print.links.any { it.keepable } }
    .maxByOrNull { it.rankKey }

/** The season-download plan: what a season keep would take, before Confirm. */
data class SeasonKeepPlan(
    val items: List<SeasonKeepItem>,
    val lockedCount: Int,
    val totalSizeBytes: Long?,
)

/**
 * Plan a whole-season download: one best keepable copy per episode.
 * An episode whose best copy is VIP-locked for this viewer counts as
 * locked, never as downloadable; a packed-only episode is skipped (its
 * file is the season pack, kept from its own banner); an episode with
 * no keepable copy at all is skipped silently — the dialog's count is
 * the episodes that will actually download. Pure so a test can pin the
 * selection without a repository.
 */
internal fun seasonKeepPlan(
    season: SeasonGroup,
    premiumAccess: Boolean,
    freeQualityCap: String,
): SeasonKeepPlan {
    var locked = 0
    val items = season.episodes.mapNotNull { episode ->
        if (episode.onlyPacked) return@mapNotNull null
        val best = episode.prints.maxByOrNull { it.rankKey } ?: return@mapNotNull null
        // The same gate keepPrint applies: a locked copy is never a
        // download, even when it is the episode's only print.
        if (!VipQualityGate.allowsResolution(best.resolution, premiumAccess, freeQualityCap)) {
            locked++
            return@mapNotNull null
        }
        val link = best.links.firstOrNull { !it.streamId.isBlank() && !it.isPageLink }
            ?: return@mapNotNull null
        SeasonKeepItem(
            handle = link.streamId,
            printLabel = best.qualityLabel.orEmpty(),
            title = episode.title ?: "Episode ${episode.numberWithinSeason}",
            sizeBytes = best.sizeBytes,
            // Defect C (8 Dec 2026): the rung's other copies ride along,
            // so the episode fails over and switches to a resumable copy
            // like a single download does — same selection, same band.
            // A page link is not a copy: it is filtered out, exactly as
            // the chosen link is.
            backupHandles = best.links
                .filter { !it.isPageLink }
                .map { it.streamId }
                .filter { it.isNotBlank() && it != link.streamId },
            band = best.resolution.wire,
        )
    }
    val sizes = items.mapNotNull { it.sizeBytes?.takeIf { size -> size > 0 } }
    return SeasonKeepPlan(
        items = items,
        lockedCount = locked,
        totalSizeBytes = sizes.sum().takeIf { sizes.isNotEmpty() },
    )
}

/** The size line of the keep-confirm dialog: a real size, or an honest unknown. */
fun keepSizeLabel(sizeBytes: Long?): String =
    sizeBytes?.takeIf { it > 0 }?.let { CacheAffordance.formatBytes(it) } ?: "Size unknown"

/**
 * The season-download confirm's one line: how many episodes, their total
 * size, and the Wi-Fi-only note only when the viewer's own switch is on.
 * "12 episodes · 4.20 GB · Wi-Fi only"; a total no episode named says so
 * instead of inventing one. 2-button detail (Nov 2026): the dialog is
 * gone, but this line still names the whole-season row in the Download
 * sheet — same words, same honesty.
 */
fun seasonKeepConfirmLine(pending: PendingSeasonKeep, wifiOnly: Boolean): String {
    val count = "${pending.items.size} episode${if (pending.items.size == 1) "" else "s"}"
    val parts = listOf(count, keepSizeLabel(pending.totalSizeBytes)) +
        if (wifiOnly) listOf("Wi-Fi only") else emptyList()
    return parts.joinToString(" · ")
}

/**
 * What a keep request needs is a file. A page is not one: DownloadManager would fetch HTML and
 * the Downloads row would then claim a film had been kept. The screen offers the page instead,
 * and says why it is not in the kept list.
 */
private const val PAGE_NOT_A_FILE =
    "This source is a page on the provider's site, not a file — open it instead of keeping it."

/** 2-button detail (Nov 2026): what the snackbar's action button does. */
enum class SnackbarAction {
    /** Open the Downloads screen — for "See downloads" and "Free space" alike. */
    SEE_DOWNLOADS,
}

sealed class DetailNavigationEvent {
    /** Navigate by OPAQUE HANDLE only — a URL in a route would live in the back stack. */
    data class PlayStream(val streamId: String, val title: String) : DetailNavigationEvent()

    /** The one hand-off this app makes, and it carries OUR OWN address. */
    data class OpenExternal(val streamId: String, val playUrl: String) : DetailNavigationEvent()

    /**
     * The server says this link is a page, not a file (`ProviderPageLinks`), so our player has
     * nothing to load. The provider's own page is shown, in the foreground, with its own controls
     * and its own conditions. It carries the OPAQUE HANDLE for the reason [PlayStream] does: the
     * screen rebuilds our redirector from the server the viewer connected to, and no upstream
     * address ever enters a back stack.
     */
    data class OpenProviderPage(val streamId: String, val title: String) : DetailNavigationEvent()

    /**
     * 2-button detail (Nov 2026): play a file already on this device
     * ("✓ Downloaded" on the Download button). The local Uri travels
     * the route — it is our own file, never an upstream address.
     * Reverse reuse (8 Dec 2026): [startMs] is the position a Play tap
     * must resume from — the work-scoped resume the stream path would
     * have honoured. 0 means "start at the beginning"; the player still
     * seeds from the file's own stored position when one exists.
     */
    data class PlayLocal(val uri: String, val title: String, val startMs: Long = 0L) : DetailNavigationEvent()

    /**
     * 2-button detail (Nov 2026): open the Downloads screen from a
     * snackbar action ("See downloads" / "Free space"). Downloads
     * never auto-navigate away from detail — only this tap does.
     */
    data object OpenDownloads : DetailNavigationEvent()

    /** A legacy device must grant storage before a public download can start. */
    data object DownloadNeedsPermission : DetailNavigationEvent()
}

/**
 * Feel-instant S4: one list row as the detail it will become — the header
 * fields only (title, poster, year, type, and the artwork, genres, rating
 * and handle the header paints). Everything the fetch still owes stays
 * absent: no releases, no synopsis, no cast, no runtime. Nothing here is
 * invented — every field is the row's own, and an empty release list is
 * the honest "not loaded yet", never "nothing to play". Pure so a test
 * can pin it without a ViewModel.
 */
internal fun optimisticDetailFromPost(post: Post): PostDetail = PostDetail(
    id = post.id,
    title = post.title,
    cleanTitle = post.cleanTitle,
    displayTitleWire = post.displayTitleWire,
    year = post.year,
    contentType = post.contentType,
    seasons = post.seasons,
    posterUrl = post.posterUrl,
    backdropUrls = post.backdropUrls,
    imdbRating = post.imdbRating,
    imdbId = post.imdbId,
    tmdbId = post.tmdbId,
    genres = post.genres,
    isAnimated = post.isAnimated,
    industry = post.industry,
    country = post.country,
    language = post.language,
    workRef = post.workRef,
)

@HiltViewModel
class DetailViewModel @Inject constructor(
    savedStateHandle: SavedStateHandle,
    @ApplicationContext private val appContext: Context,
    private val catalogRepository: CatalogRepository,
    private val favoritesRepository: FavoritesRepository,
    private val followedSeriesRepository: FollowedSeriesRepository,
    private val titleFeedbackRepository: TitleFeedbackRepository,
    private val deviceDownloads: DeviceDownloadsRepository,
    private val apiProvider: ApiProvider,
    private val syncAccountRepository: SyncAccountRepository,
    private val settingsRepository: ServerSettingsRepository,
    private val watchHistoryDao: WatchHistoryDao,
    private val syncedProgressDao: SyncedProgressDao,
    private val connectivityProbe: ConnectivityProbe,
    /** Smart downloader (8 Dec 2026): only for the honest reuse message — the service adopts. */
    private val adoption: SmartDownloadAdoption,
    /**
     * Multimovies UI/UX top-10 #6 (Dec 2026): the remembered server — the
     * print that actually played last visit. Nullable with a null default
     * so the ViewModel stays constructible without the store (tests, and
     * any caller that ranks fresh); a null store means "no memory", never
     * an error.
     */
    private val preferredPrintStore: PreferredPrintStore? = null,
) : ViewModel() {

    private val postId: Int = (savedStateHandle[Screen.Detail.ARG_POST_ID] as? String)?.toIntOrNull()
        ?: (savedStateHandle[Screen.Detail.ARG_POST_ID] as? Int)
        ?: -1

    /**
     * Phase 7 (M1): the v2 work id, when this screen was opened from a v2 list.
     * -1 means "not a v2 row" — the v1 path below. A nav argument arrives as a
     * Long from the typed argument, or as a String from a deep link; both read.
     */
    private val workId: Long = (savedStateHandle[Screen.Detail.ARG_WORK_ID] as? Long)
        ?: (savedStateHandle[Screen.Detail.ARG_WORK_ID] as? String)?.toLongOrNull()
        ?: (savedStateHandle[Screen.Detail.ARG_WORK_ID] as? Int)?.toLong()
        ?: -1L

    /**
     * Round-6 motion (Nov 2026): the shared-element key for this
     * title's hero — "poster-<workId>" for a v2 row, "poster-<postId>"
     * for a v1 row. The same id the navigation route carried, so it
     * matches the key the source poster (Library / Search / Home)
     * registered. The hero carries sharedElement(key) only once the
     * infra's SharedTransitionLayout hands the screen its scopes;
     * until then this is just the key, and the hero renders exactly
     * as before.
     */
    val sharedElementKey: String
        get() = if (workId >= 0) "poster-$workId" else "poster-$postId"

    /** The v1 post id the favorite/resume/adoption calls may use — 0 until the v2 bridge resolves. */
    private var resolvedPostId: Int = postId

    /**
     * Chunk 2 (2026-11-29, D-GAP-1 + D-GAP-4): the last post-health
     * keys this screen recorded — one for the dead end, one for the
     * similar-rail failure. A dead end is a state the ViewModel
     * re-publishes on every refresh, so the record fires only on a
     * transition (see [postHealthRecordKey]): a repeat publish of the
     * same reason is not a new failure.
     */
    private var lastRecordedDeadEndKey: String? = null
    private var lastRecordedRailKey: String? = null

    private val _uiState = MutableStateFlow(DetailUiState())
    val uiState = _uiState.asStateFlow()

    // Detail redesign (Nov 2026) — Cast: the server's chromecast switch
    // and the network's discoverable receivers, as the ViewModel last saw
    // them. The same two facts the player gated its button on, minus the
    // lock (this page has no player lock to honour — the service still
    // enforces its own gate at transfer time).
    private var castFeatureEnabled: Boolean = true
    private var castDevicesAvailable: Boolean = false
    /** DT-3: true once the viewer picked the episode row's season by hand — the default then stops overriding it. */
    private var episodeRowSeasonUserPicked: Boolean = false
    private val castAvailabilityTracker = CastAvailabilityTracker(appContext)

    private fun recomputeCastAvailable() {
        _uiState.update {
            it.copy(castAvailable = castAvailableFor(castDevicesAvailable, castFeatureEnabled))
        }
    }

    /**
     * P2 cast (Nov 2026): the cast row's photos, resolved once per
     * detail load. Each name fetches concurrently (the repository
     * caches per process, so a re-open costs nothing); a per-name
     * failure — 503, network — swallows to null, so one dead lookup
     * never fails the row. Names already in [DetailUiState.castPhotos]
     * are not re-fetched.
     */
    private fun loadCastPhotos(names: List<String>) {
        val missing = names.filter { it !in _uiState.value.castPhotos }
        if (missing.isEmpty()) return
        viewModelScope.launch {
            val resolved = missing.map { name ->
                async {
                    val photoUrl = try {
                        catalogRepository.getPerson(name)?.photoUrl
                    } catch (ex: CancellationException) {
                        throw ex
                    } catch (_: Exception) {
                        null
                    }
                    name to photoUrl
                }
            }.awaitAll().toMap()
            _uiState.update {
                it.copy(castPhotos = it.castPhotos + resolved)
            }
        }
    }

    private fun observeCastAvailable() {
        viewModelScope.launch {
            settingsRepository.castFeatureEnabled.collect { enabled ->
                castFeatureEnabled = enabled
                recomputeCastAvailable()
            }
        }
        viewModelScope.launch {
            castAvailabilityTracker.devicesAvailable.collect { available ->
                castDevicesAvailable = available
                recomputeCastAvailable()
            }
        }
    }

    private val _navEvents = MutableSharedFlow<DetailNavigationEvent>()
    val navEvents: SharedFlow<DetailNavigationEvent> = _navEvents.asSharedFlow()

    // Detail-crash NPE (2026-11-28, Revyl trace): Kotlin runs property
    // initializers and init blocks in TEXTUAL order, and init launches
    // collectors on Dispatchers.Main.immediate whose first StateFlow emit
    // lands SYNCHRONOUSLY, during init itself — the trace proves it (the
    // <init> frame sits under the emit). These fields are read on that
    // first emit (publishPrimaryActions, via observeDownloads), so they
    // MUST be declared above init: before this move, freeQualityCap sat
    // below init and was still JVM-default null when qualityChipsFor read
    // it, which killed the process on the first Detail open of a cold
    // process. NEVER declare a field read on the init path below init.
    private var serverVip: Boolean = false

    /**
     * The operator's switch, not this screen's opinion. On is the shipped default — the
     * fail-closed mirror of the server gate (seeded and live ON): until remote config
     * says otherwise, a free viewer is never offered a rung the server will 402.
     * [premiumAccess] is what every gate call below actually passes.
     */
    private var qualityGateEnabled: Boolean = true
    private var freeQualityCap: String = "720p"
    /** Data Saver and Wi-Fi-only downloads — both on by default, both the viewer's own choice. */
    private var dataSaver: Boolean = true
    private var wifiOnlyDownloads: Boolean = true

    /** True while the network is Wi-Fi; anything else is mobile data for these two switches. */
    private val onWifi: Boolean get() = connectivityProbe.current() == NetworkClass.WIFI

    /**
     * Diagnostics overhaul (2026-11-29): the transient failure this
     * detail load already survived — a timed-out or broken detail
     * attempt that a retry then answered. Read by
     * [publishViewerContent] when the answer turns out to hold zero
     * releases, so the dead end can say the load fought the network
     * instead of silently claiming the title has no versions. Null on
     * a clean load, and reset at the top of every [loadDetail]. A
     * field read on the init path lives ABOVE init — see the
     * Detail-crash note on [serverVip].
     */
    private var lastLoadFailure: ApiOutcome? = null

    /**
     * The viewer's regional-dub preference; [UserRegion.DEFAULT] until DataStore answers,
     * which already is the shipped default. It only reorders the release selector.
     */
    private var userRegion: String = UserRegion.DEFAULT

    /**
     * The operator's `feature_flags.downloads`, on until the board says otherwise. Obeyed at
     * [keep], the one choke point every keep affordance on this screen funnels through, so
     * switching the feature off stops bytes reaching the device rather than merely hiding a row.
     */
    private var downloadsEnabled: Boolean = true

    /** Who may see the top rungs: a confirmed member holding a live VIP pass, or everyone while the switch is off. */
    private val premiumAccess: Boolean get() =
        VipQualityGate.premiumAccess(
            qualityGateEnabled,
            // Session 153: the entitlement flag alone does not open them —
            // the stream serves a gated band only to a caller carrying the
            // pass, so a `vip=true` without one is a free viewer for quality
            // purposes. Every gate call below reads this one property, so the
            // ladder, the card, the player Auto and the preresolve all agree.
            qualityVipAccess(serverVip, syncAccountRepository.hasLiveVipPass()),
        )

    // Frame-audit D1 (29 Nov 2026): handles of device downloads this
    // Detail started, so the live banner only ever tracks this title's
    // download — never another screen's.
    // Device-proof crash (7 Dec 2026, Revyl build 2811): these two MUST
    // live above init, like freeQualityCap above (2026-11-28 NPE). The
    // init block launches observeDownloads, whose first StateFlow emit
    // lands synchronously during init and runs updateDownloadBanner —
    // whose rows.filter reads bannerHandles. Below init the field was
    // still JVM-default null, and the filter predicate only runs when
    // rows is non-empty, so a clean open never touched it and the crash
    // waited for the first finished download (Search → detail after a
    // download died twice with "Radd keeps stopping").
    private val bannerHandles = mutableSetOf<String>()
    private var bannerClearJob: Job? = null

    // Spacious progress lane (7 Dec 2026): the ledger rows the
    // collector last saw, and the last published per-title progress
    // with its publish time — the ~100 ms throttle's memory. Above
    // init like bannerHandles (2026-11-28 NPE): the collector's first
    // emit runs publishDownloadProgress, which reads these.
    private var latestDownloadRows: List<DeviceDownload> = emptyList()
    private var lastDownloadProgress: DetailDownloadProgress? = null
    private var lastDownloadProgressPublishMs: Long = 0L

    init {
        // B5: opening any title is the first browse — the first-run Pick 3
        // card waits for it, so a viewer who came from Search or Similar
        // unlocks it too, not only a Home tap. Fire-and-forget, same as the
        // other one-time flags; the write is idempotent.
        viewModelScope.launch {
            runCatching { settingsRepository.setFirstBrowseDone(true) }
        }
        loadDetail()
        observeFavorite()
        observeEntitlement()
        observeDownloads()
        observeCastAvailable()
    }

    /**
     * Which episodes are already on this device: READY downloads only,
     * by their handle. A row still downloading is not downloaded yet —
     * the check appears the moment the bytes land, not while they move.
     * The moving ones ride along as [DetailUiState.downloadingHandles],
     * so the row can say "Downloading" while the keep runs (Detail
     * review, Nov 2026, P1).
     */
    private fun observeDownloads() {
        viewModelScope.launch {
            deviceDownloads.downloads.collect { rows ->
                // Spacious progress lane: the ledger snapshot the
                // per-title progress publishes from.
                latestDownloadRows = rows
                _uiState.update {
                    it.copy(
                        downloadedHandles = rows
                            .filter { row -> row.state == DeviceDownloadState.READY && row.handle.isNotBlank() }
                            .map { it.handle }
                            .toSet(),
                        downloadingHandles = rows
                            .filter { row ->
                                (row.state == DeviceDownloadState.QUEUED ||
                                    row.state == DeviceDownloadState.DOWNLOADING) &&
                                    row.handle.isNotBlank()
                            }
                            .map { it.handle }
                            .toSet(),
                        // 2-button detail (Nov 2026): the local file per
                        // downloaded handle, so "✓ Downloaded" plays it.
                        downloadedLocalUris = rows
                            .filter { row ->
                                row.state == DeviceDownloadState.READY &&
                                    row.handle.isNotBlank() &&
                                    !row.localUri.isNullOrBlank()
                            }
                            .associate { it.handle to it.localUri!! },
                    )
                }
                // The Download button flips to "✓ Downloaded" the moment
                // the file lands — its label is computed, not stored.
                publishPrimaryActions()
                // Frame-audit D1: the live banner rides the same
                // collector — real bytes / percent / ETA while the
                // download moves, "Downloaded ✓" when it lands.
                updateDownloadBanner(rows)
                // Spacious progress lane: the inline progress row and
                // the sheet rungs ride the same collector, from the
                // same rows — one ledger, three paintings of it.
                publishDownloadProgress()
            }
        }
    }

    /**
     * Frame-audit D1 (29 Nov 2026): arm the live banner for a download
     * this Detail just started. The banner shows at once ("Downloading
     * …") and the collector takes over with live numbers on the next
     * progress tick — the viewer never waits for the first tick to know
     * the download started.
     */
    private fun armDownloadBanner(handle: String, printLabel: String) {
        if (handle.isBlank()) return
        bannerHandles += handle
        bannerClearJob?.cancel()
        _uiState.update {
            it.copy(
                downloadBanner = DownloadBannerState(
                    text = "Downloading $printLabel…",
                    progress = null,
                    isComplete = false,
                    handle = handle,
                ),
            )
        }
    }

    /** Frame-audit D1: the banner from the live device-download rows. */
    private fun updateDownloadBanner(rows: List<DeviceDownload>) {
        val active = rows.filter { it.handle in bannerHandles }
        if (active.isEmpty()) {
            // A completed banner survives until its 4 s auto-dismiss,
            // even if the row leaves the list first.
            if (_uiState.value.downloadBanner?.isComplete != true) {
                _uiState.update { it.copy(downloadBanner = null) }
            }
            return
        }
        val row = active.firstOrNull {
            it.state == DeviceDownloadState.DOWNLOADING || it.state == DeviceDownloadState.QUEUED
        } ?: active.firstOrNull {
            it.state == DeviceDownloadState.PAUSED ||
                it.state == DeviceDownloadState.PARTIAL ||
                it.state == DeviceDownloadState.FAILED
        } ?: active.firstOrNull { it.state == DeviceDownloadState.READY }
            ?: return
        val banner = downloadBannerText(row)
        val current = _uiState.value.downloadBanner
        if (current?.handle == banner.handle && current.text == banner.text &&
            current.isComplete == banner.isComplete
        ) return
        _uiState.update { it.copy(downloadBanner = banner) }
        if (banner.isComplete) {
            bannerClearJob?.cancel()
            bannerClearJob = viewModelScope.launch {
                delay(4_000)
                if (_uiState.value.downloadBanner?.handle == banner.handle) {
                    bannerHandles.remove(banner.handle)
                    _uiState.update { it.copy(downloadBanner = null) }
                }
            }
        } else {
            bannerClearJob?.cancel()
        }
    }

    /**
     * Frame-audit D1: the banner's words, from the row's real numbers —
     * the same bytes / percent / speed / ETA language the Downloads row
     * speaks, so the banner and the row never disagree. A size the
     * server never named shows bytes-so-far alone, never a guessed total.
     */
    private fun downloadBannerText(row: DeviceDownload): DownloadBannerState {
        val label = row.printLabel.ifBlank { row.title }
        val progress = row.progress.takeIf { row.bytesTotal > 0 }
        return when (row.state) {
            DeviceDownloadState.QUEUED ->
                DownloadBannerState("Queued — $label", progress, isComplete = false, handle = row.handle)
            DeviceDownloadState.DOWNLOADING -> {
                val percent = row.percent?.let { " · $it%" } ?: ""
                val bytes = if (row.bytesTotal > 0) {
                    "${QualityOption.formatBytes(row.bytesDownloaded)} / ${QualityOption.formatBytes(row.bytesTotal)}"
                } else {
                    QualityOption.formatBytes(row.bytesDownloaded)
                }
                val speed = if (row.stalled) {
                    "Stalled — check connection"
                } else if (row.bytesPerSec > 0) {
                    DownloadSpeed.formatSpeed(row.bytesPerSec) +
                        (DownloadSpeed.formatEta(row.etaSeconds)?.let { " · ${it.removePrefix("about ")}" } ?: "")
                } else {
                    "calculating…"
                }
                DownloadBannerState(
                    "Downloading $label$percent · $bytes · $speed",
                    progress, isComplete = false, handle = row.handle,
                )
            }
            DeviceDownloadState.PAUSED -> DownloadBannerState(
                "Paused — ${QualityOption.formatBytes(row.bytesDownloaded)} of " +
                    "${QualityOption.formatBytes(row.bytesTotal)} saved",
                progress, isComplete = false, handle = row.handle,
            )
            DeviceDownloadState.PARTIAL -> DownloadBannerState(
                "Partially saved — retry to finish the missing parts",
                progress, isComplete = false, handle = row.handle,
            )
            DeviceDownloadState.READY -> DownloadBannerState(
                "Downloaded ✓", progress = 1f, isComplete = true, handle = row.handle,
            )
            DeviceDownloadState.FAILED -> DownloadBannerState(
                "Download failed — resume from Downloads",
                progress, isComplete = false, handle = row.handle,
            )
        }
    }

    /**
     * Spacious progress lane (7 Dec 2026): every handle that can name
     * a download of THIS title — every print's stream id across the
     * whole work (all seasons and episodes, not only the next one: a
     * season batch downloads episodes beyond the next) plus the
     * prepare answer's own stream ids. The same handle shape
     * [DeviceDownload.handle] carries, so the ledger match is exact —
     * never a title guess, never another title's row.
     */
    private fun titleDownloadHandles(): Set<String> {
        val state = _uiState.value
        val handles = mutableSetOf<String>()
        state.layout?.let { layout ->
            val prints = layout.workPrints +
                layout.seasons.flatMap { season ->
                    season.episodes.flatMap { episode -> episode.prints } + season.packedPrints
                }
            handles += prints.flatMap { it.links }.map { it.streamId }
        }
        (state.downloadPrepare as? DownloadPrepareState.Ready)?.qualities
            ?.mapNotNull { it.streamId }
            ?.let { handles += it }
        return handles.filter { it.isNotBlank() }.toSet()
    }

    /**
     * Spacious progress lane: publish this title's active download
     * (and the per-handle map for the sheet rungs) from the latest
     * ledger rows. The throttle lives in
     * [shouldPublishDownloadProgress]: presence, row and state changes
     * publish at once, a percent-only change waits out the ~100 ms
     * gap. Called from the ledger collector and from
     * [publishPrimaryActions] — the handles change when the layout
     * lands, and a download that already existed must appear then,
     * not only on the next ledger tick.
     */
    private fun publishDownloadProgress() {
        val handles = titleDownloadHandles()
        val candidate = activeDownloadForTitle(latestDownloadRows, handles)
        val nowMs = System.currentTimeMillis()
        if (!shouldPublishDownloadProgress(
                lastDownloadProgress,
                candidate,
                lastDownloadProgressPublishMs,
                nowMs,
            )
        ) {
            return
        }
        lastDownloadProgress = candidate
        lastDownloadProgressPublishMs = nowMs
        val byHandle = downloadProgressByHandleFor(latestDownloadRows, handles)
        _uiState.update {
            it.copy(downloadProgress = candidate, downloadProgressByHandle = byHandle)
        }
    }

    private fun observeEntitlement() {
        viewModelScope.launch {
            syncAccountRepository.entitlement.collect { earned ->
                serverVip = earned?.vip == true
                publishViewerContent()
            }
        }
        // N-05 (APP-03): no rewarded-pass collector here — the pass gates nothing on
        // Detail (the quality gate reads server VIP only, and "direct downloads" are not
        // gated by the pass), so collecting its expiry was dead state. AdFreeReader is
        // the one reader that needs the stored expiry, for the ad surfaces.
        viewModelScope.launch {
            settingsRepository.qualityGateEnabled.collect { enabled ->
                qualityGateEnabled = enabled
                publishViewerContent()
            }
        }
        viewModelScope.launch {
            settingsRepository.freeQualityCap.collect { cap ->
                freeQualityCap = cap
                publishViewerContent()
            }
        }
        viewModelScope.launch {
            settingsRepository.dataSaver.collect { enabled ->
                dataSaver = enabled
            }
        }
        viewModelScope.launch {
            settingsRepository.wifiOnlyDownloads.collect { enabled ->
                wifiOnlyDownloads = enabled
                _uiState.update { it.copy(wifiOnlyDownloads = enabled) }
            }
        }
        viewModelScope.launch {
            settingsRepository.userRegion.collect { region ->
                userRegion = region
                _uiState.update { it.copy(region = region) }
                publishViewerContent()
            }
        }
        viewModelScope.launch {
            settingsRepository.downloadsFeatureEnabled.collect { enabled ->
                downloadsEnabled = enabled
            }
        }
        // MX #7 — Kids Lock: the live flag. Turning it on while a detail
        // is open re-checks the title on screen — a non-appropriate one
        // blocks at once instead of waiting for a reload. Turning it off
        // while blocked reloads the title the mode had hidden.
        viewModelScope.launch {
            settingsRepository.kidsModeActive.collect { active ->
                val wasBlocked = _uiState.value.kidsBlocked
                _uiState.update { it.copy(kidsMode = active) }
                if (active) {
                    val current = rawDetail
                    if (current != null && !KidsLock.isKidAppropriate(current)) {
                        blockDetail()
                    }
                } else if (wasBlocked) {
                    loadDetail()
                }
            }
        }
    }

    /** The ungated catalog answer; every gated view is derived from it on entitlement change. */
    private var rawDetail: PostDetail? = null

    /**
     * Rebuild the presentation from the raw detail and the current viewer. Both the print list
     * and the quality ladder go through [VipQualityGate]; a VIP viewer gets the original objects
     * back unchanged, so this costs nothing on the ordinary paid path.
     */
    private fun publishViewerContent() {
        val detail = rawDetail
        if (detail == null) {
            return
        }
        val artwork = detail.backdropList.ifEmpty {
            listOfNotNull(detail.posterUrl?.takeIf(String::isNotBlank))
        }
        val full = ReleaseLayoutBuilder.build(
            detail.contentType,
            detail.releases,
            artwork,
            detail.seasonArtwork,
            region = userRegion,
            episodeGuide = detail.episodeGuide,
        )
        val state = _uiState.value
        // Detail redesign (Nov 2026): the ladder is the whole work's —
        // the per-episode quality cards left with the episode rows, and a
        // series picks its picture in the player.
        val scope = QualityLadder.forNumberedScope(
            detail.optionGroups,
            null,
            null,
        )
        val premiumLocked = qualityGateEnabled && !serverVip && (
            VipQualityGate.hasPlayablePremiumPrints(full, freeQualityCap) ||
                scope.options.any {
                    (VipQualityGate.isPremiumBand(it.band, freeQualityCap) || VipQualityGate.isPremiumLabel(it.title, freeQualityCap)) &&
                        it.band !in scope.downloadOnlyBands
                }
            )
        // Detail review (Nov 2026, P1): what this viewer can watch, as
        // a pill, not a sentence — VIP reads as one word, a free viewer
        // reads the cap. The free cap is the operator's, so the pill
        // names it rather than a hardcoded 720p.
        val hasPrints = full.workPrints.isNotEmpty() ||
            full.seasons.any { it.hasAnyPrint }
        val includedPill = if (!hasPrints) {
            null
        } else if (!qualityGateEnabled) {
            // F4 (user decision 04:42 PKT 20 Nov): with the gate off, free
            // 4K for everyone, so no pill at all — not even for a VIP
            // viewer, whose "VIP" would imply premium content that isn't
            // gated. The pill returns automatically when the gate is
            // switched on.
            null
        } else if (serverVip || premiumLocked) {
            "VIP"
        } else {
            "Free · up to $freeQualityCap"
        }
        // The gated layout is computed once and shared: the state update
        // below and the dead-end reason both read it, so the page and its
        // reason can never disagree about what this viewer may take.
        val gatedLayout = VipQualityGate.gate(full, premiumAccess, freeQualityCap)
        val gatedPrints = gatedLayout.workPrints +
            gatedLayout.seasons.flatMap { season -> season.episodes.flatMap { it.prints } + season.packedPrints }
        val deadEndReason = deadEndReasonFor(
            hasReleases = full.totalPrints > 0,
            gatedHasPrints = gatedPrints.isNotEmpty(),
            // RankedPrint.canStart lives in DetailScreen; here it is the
            // same two facts spelled out (a file that plays, or a page).
            gatedPlayable = gatedPrints.any { it.playableHere || it.opensProviderPage },
            gatedKeepable = gatedPrints.any { print -> print.links.any { it.keepable } },
            premiumLocked = premiumLocked,
            // Diagnostics overhaul (2026-11-29): a zero-release answer
            // that arrived over a degraded load says so — see
            // [deadEndReasonFor].
            loadFailure = lastLoadFailure,
        )
        _uiState.update {
            it.copy(
                layout = gatedLayout,
                ladder = VipQualityGate.gate(scope, premiumAccess, freeQualityCap),
                vip = serverVip,
                premiumSourcesLocked = premiumLocked,
                includedPill = includedPill,
                deadEndReason = deadEndReason,
                deadEndKeepPrint = deadEndKeepPrint(gatedPrints, premiumAccess, freeQualityCap),
            )
        }
        // Chunk 2 (2026-11-29, D-GAP-1 + D-GAP-4): the dead end is no
        // longer UI-only — the same sentence the screen shows is
        // recorded per post, so the Problems view can rank unhealthy
        // posts. Only on a transition (see [postHealthRecordKey]): a
        // re-publish of the same reason is the same dead end, not a
        // new one. A healthy publish clears the key, so a LATER dead
        // end with the same reason is a new transition and records
        // again. In release the bus is the no-op, so this is free.
        if (deadEndReason == null) lastRecordedDeadEndKey = null
        postHealthRecordKey(detail.id, deadEndReason, lastRecordedDeadEndKey)?.let { key ->
            lastRecordedDeadEndKey = key
            DiagnosticsBus.recordPostHealth(
                postId = detail.id.toString(),
                title = detail.title,
                outcome = PostHealthOutcome.DEAD_END,
                cause = deadEndReason,
            )
        }
        // 2-button detail (Nov 2026): the two buttons are computed from
        // the same gated layout — labels, enabled state and the tap
        // decision can never disagree about what this viewer may take.
        publishPrimaryActions()
        loadResume()
    }

    /**
     * The resume point and episode marks for this title, from the history
     * this device wrote. A title never watched has neither, and the screen
     * shows a plain Play button instead of a Resume one.
     */
    private fun loadResume() {
        val workRef = _uiState.value.post?.workRef?.takeIf { it.isNotBlank() }
        if (workRef == null) {
            // No work identity, so no history to look up — the lookup is
            // settled with "never watched", not left hanging.
            _uiState.update { it.copy(resumeLoaded = true) }
            publishPrimaryActions()
            return
        }
        viewModelScope.launch {
            val rows = runCatching { watchHistoryDao.findWork(workRef) }.getOrNull()
            if (rows == null) {
                _uiState.update { it.copy(resumeLoaded = true) }
                publishPrimaryActions()
                return@launch
            }
            val resume = resumePointFor(rows)
            // The button only shows when its print is still on the page:
            // a resume whose episode lost every print is a dead button.
            val playable = _uiState.value.layout?.let { resumePrintFor(it, resume) != null } ?: false
            _uiState.update {
                it.copy(
                    resume = resume,
                    resumePlayable = playable,
                    resumeLoaded = true,
                    episodeProgress = episodeProgressFor(rows),
                )
            }
            // 2-button detail (Nov 2026): the Play label flips to Resume
            // the moment history answers — it is computed, not stored.
            publishPrimaryActions()
            // Verified-only downloads (Dec 2026): the progress that just
            // landed can advance the next episode past the one prepare
            // verified at load — re-verify for the new target when it did.
            maybeReprepareDownload()
            // S-11: the same landing can advance the next episode past
            // the one the load-time rung pass covered — pre-resolve the
            // new target's print when it moved.
            maybePreresolveNextEpisode()
        }
    }

    /** Play the Resume button's episode: its best print, not the work's. */
    fun playResume() {
        val layout = _uiState.value.layout ?: return
        val print = resumePrintFor(layout, _uiState.value.resume) ?: return
        playPrint(print)
    }

    // ------------------------------------------------------------------
    // 2-button detail (Nov 2026)
    //
    // The detail page has exactly two buttons — Play and Download.
    // Quality is chosen on the page itself now (APP-02, Phase 4: the
    // selector chips above the buttons, or the browse sheet they open) —
    // the pre-play sheet is gone, so the first tap plays at once
    // (APP-01). The helpers these entry points share live in
    // TwoButtonDetail.kt.
    // ------------------------------------------------------------------

    /**
     * P1 fix: the ladder for one episode, resolved from the detail's own
     * option groups and gated the same way the whole-work ladder is.
     * The detail ladder is built whole-work scope, so for a
     * multi-episode series it is EMPTY and nothing staged from it arms
     * the in-player switch — this is the ladder a series episode
     * actually plays from, and the one [playV2Bundle] stages.
     */
    fun ladderForEpisode(season: Int, episode: Int): LadderForScope {
        val groups = rawDetail?.optionGroups ?: return LadderForScope.EMPTY
        return ladderForEpisodeScope(groups, season, episode, premiumAccess, freeQualityCap)
    }

    /**
     * Audit Detail #1 (Nov 2026): the ladder the Video row chooses
     * from — the next episode's for a series (the same scope Play
     * uses), the whole work's otherwise. A series episode with no
     * ladder falls back to the whole-work ladder, which is EMPTY for a
     * multi-episode series by design — so the row hides there instead
     * of offering another episode's qualities.
     */
    private fun videoScopeLadder(state: DetailUiState = _uiState.value): LadderForScope {
        val layout = state.layout ?: return state.ladder
        if (!layout.isSeriesLike) return state.ladder
        val next = nextUnwatchedEpisode(layout, state.episodeProgress) ?: return state.ladder
        val episodeLadder = ladderForEpisode(next.first, next.second)
        return if (episodeLadder.isEmpty) state.ladder else episodeLadder
    }

    /**
     * The two buttons, computed from the same state the decision tree
     * reads — labels, enabled state and hints can never disagree with
     * what the tap does. Called whenever the inputs change: detail
     * load, entitlement change, resume landing, download landing.
     */
    private fun publishPrimaryActions() {
        val state = _uiState.value
        val layout = state.layout
        val resume = state.resume.takeIf { state.resumePlayable }
        val bestPrint = layout?.let { bestPlayablePrintOf(it, premiumAccess, freeQualityCap) }
        // APP-02: the selector's chips, from the same scope Play uses —
        // and the selection re-validated against them, so a stale or
        // newly-locked band falls back to Auto instead of labelling a
        // button with a quality the tap cannot play.
        val chips = qualityChipsFor(selectorLadder(), premiumAccess, freeQualityCap)
        val resolvedBand = resolveSelectedBand(chips, state.selectedBand)
        val allPrints = layout?.let {
            it.workPrints +
                it.seasons.flatMap { season -> season.episodes.flatMap { e -> e.prints } + season.packedPrints }
        }.orEmpty()
        val providerOnly = bestPrint == null && allPrints.any { it.opensProviderPage }
        val canPlay = resume != null || bestPrint != null

        // --- Play -------------------------------------------------------
        // Audit Detail #1 (Nov 2026): the button no longer bakes a
        // quality into its label — the Video row below it carries the
        // quality now ("Video: 720p" / "Video: Auto · up to 1080p").
        // Resume keeps its episode + time left: that is resume info,
        // not a quality claim.
        var playLabel: String
        var playHint: String? = null
        when {
            resume != null -> {
                playLabel = resume.label
            }
            layout?.isSeriesLike == true -> {
                val next = nextUnwatchedEpisode(layout, state.episodeProgress)
                if (next == null) {
                    playLabel = "Play"
                    playHint = state.deadEndReason ?: "No working link right now. Try again later."
                } else {
                    val (season, episode) = next
                    val episodeLadder = ladderForEpisode(season, episode)
                    // Screenshot pass 4 (1 Dec 2026): only an EXPLICIT
                    // pick names the button. The old fallback named the
                    // ladder's Auto pointer ("Play S1 E3 · 1080p") while
                    // the tap plays Auto, which starts at the 480p
                    // default — the footer then honestly reads 480P and
                    // the button looks like a lie. An Auto tap reads
                    // without a band, like the HLS branch below it.
                    val band = selectedRungFor(episodeLadder, resolvedBand)?.band
                    playLabel = if (band != null) "Play S$season E$episode · $band" else "Play S$season E$episode"
                }
            }
            state.ladder.options.any { isHlsOption(it) && it.playsHere && it.streamId.isNotBlank() } -> {
                // HLS available: the tap starts Auto — the quality
                // changes in-player.
                playLabel = "Play"
                playHint = "Plays instantly, quality changes while playing."
            }
            else -> {
                // Screenshot pass 4 (1 Dec 2026): only an EXPLICIT pick
                // names the button — the same over-promise as the series
                // branch above. The old fallback named the ladder's Auto
                // pointer ("Play · 1080p") while the tap plays Auto from
                // the 480p default, so the player footer honestly read
                // 480P against a 1080p promise. An Auto tap reads plain
                // "Play", like the HLS branch above it.
                val band = selectedRungFor(state.ladder, resolvedBand)?.band
                playLabel = if (band != null) "Play · $band" else "Play"
            }
        }
        if (providerOnly) {
            playLabel = "Watch on the provider's page"
            playHint = "This title plays on the provider's own page, with its own player and ads."
        }
        val playEnabled = canPlay || providerOnly
        if (!playEnabled) {
            playHint = state.deadEndReason ?: "No working link right now. Try again later."
        }

        // --- Download ---------------------------------------------------
        // Audit Detail #2 (Nov 2026): the button names its cost before
        // the tap — the band and the size the server named, never
        // invented. A series names its episode too. The band is the
        // viewer's Video-row pick when one is set, else the sheet's
        // recommended band.
        val downloadedUri = downloadedUriForTitle()
        val videoLadder = videoScopeLadder(state)
        // Frame-audit P2 (29 Nov 2026): the Video row shows what actually
        // plays — when Auto's pick is capped to 480p by Data Saver on
        // mobile data, the row says "Auto · starts at 480p" instead of
        // promising the ceiling while the first frame plays at 480p.
        val videoQualityText = videoQualityTextFor(
            videoLadder,
            state.selectedBand,
            dataSaverCapped = resolvedBand == LadderForScope.AUTO && run {
                val best = videoLadder.effectiveAutoBand
                    ?: videoLadder.options.firstOrNull { it.playsHere && it.streamId.isNotBlank() && !it.isProviderPage }?.band
                best != null &&
                    DataSaver.capBand(best, videoLadder.options.map { it.band }, dataSaver, onWifi) != best
            },
        )
        // APP-02: the Download button names the picked band — and its
        // size when the server named one, never invented (audit Detail
        // #2: the blind download). Auto keeps the bare "Download".
        // These are the LEGACY rules — the prepare verdict below
        // overrides them whenever a prepare ran for this title, so the
        // button is the verified answer, never the ladder's guess.
        val legacyDownloadLabel = if (downloadedUri != null) {
            "✓ Downloaded"
        } else if (resolvedBand != LadderForScope.AUTO) {
            val picked = chips.firstOrNull { it.band == resolvedBand }
            // Frame-audit D1: the size is the plausible one only.
            val size = picked?.option?.sizeBytes
                ?.let { QualityOption.plausibleSizeLine(it)?.let { line -> " · $line" } }.orEmpty()
            "Download · $resolvedBand$size"
        } else {
            "Download"
        }
        val legacyDownloadEnabled = when {
            state.kidsMode -> false
            layout == null -> false
            layout.isSeriesLike -> {
                val next = nextUnwatchedEpisode(layout, state.episodeProgress)
                next != null && (
                    ladderForEpisode(next.first, next.second).options
                        .any { it.streamId.isNotBlank() && !it.isProviderPage } ||
                        episodeHasKeepable(layout, next.first, next.second)
                    )
            }
            else -> state.ladder.options.any { it.streamId.isNotBlank() && !it.isProviderPage } ||
                state.deadEndKeepPrint != null
        }
        val legacyDownloadHint = when {
            state.kidsMode -> "Downloads are off in Kids Mode."
            downloadedUri != null -> "Saved on this device — tap to play it."
            layout?.isSeriesLike == true -> "Save the next episode or the whole season."
            !legacyDownloadEnabled -> "Nothing to save for this title."
            else -> null
        }
        // Verified-only downloads (Dec 2026): the prepare verdict owns
        // the button. While it is in flight the button reads "Preparing
        // download..." and is disabled; with verified qualities it reads
        // plain "Download" and is enabled; with none it reads "No
        // download available" and is disabled — no toast, no popup, and
        // no tap that can end in "could not verify". A title already on
        // this device, Kids Mode, and a title with no prepare at all keep
        // the legacy rules above, unchanged.
        val (downloadLabel, downloadEnabled, downloadHint) = downloadButtonState(
            downloadedUri = downloadedUri,
            kidsMode = state.kidsMode,
            prepare = state.downloadPrepare,
            legacyLabel = legacyDownloadLabel,
            legacyEnabled = legacyDownloadEnabled,
            legacyHint = legacyDownloadHint,
            isSeriesLike = layout?.isSeriesLike == true,
            // Season-scope prepare: the hint names what the tap can
            // actually save — the next episode, or the whole season
            // alone when only a later episode verified.
            nextEpisode = nextUnwatchedEpisode(layout, state.episodeProgress),
        )

        _uiState.update {
            it.copy(
                playLabel = playLabel,
                playEnabled = playEnabled,
                playHint = playHint,
                videoQualityText = videoQualityText,
                downloadLabel = downloadLabel,
                downloadEnabled = downloadEnabled,
                downloadHint = downloadHint,
                downloadedUri = downloadedUri,
                // DT-3: the next episode and the episode row's season,
                // from the same inputs Play reads — the row and the
                // button can never disagree about what is next. The
                // season default only applies until the viewer picks a
                // season by hand (selectEpisodeRowSeason); a hand-picked
                // season the layout no longer carries falls back to the
                // default instead of stranding the row.
                nextEpisode = nextUnwatchedEpisode(layout, state.episodeProgress),
                episodeRowSeason = if (episodeRowSeasonUserPicked) {
                    state.episodeRowSeason?.takeIf { season ->
                        layout?.seasons?.any { it.number == season } == true
                    } ?: defaultEpisodeRowSeason(layout, state.episodeProgress, resume)
                } else {
                    defaultEpisodeRowSeason(layout, state.episodeProgress, resume)
                },
                // APP-02: the selector's chips and the re-validated
                // selection — published beside the labels, from the same
                // inputs, so the chips and the buttons can never disagree.
                qualityOptions = chips.map { chip -> chip.option },
                lockedQualityBands = chips.filter { chip -> chip.isLocked }.map { chip -> chip.band }.toSet(),
                selectedBand = resolvedBand,
            )
        }
        // Spacious progress lane: the handles change when the layout
        // lands — a download that already existed must appear then,
        // not only on the next ledger tick.
        publishDownloadProgress()
    }

    /** True when one episode has a copy this viewer may keep. */
    private fun episodeHasKeepable(layout: ReleaseLayout, season: Int, episode: Int): Boolean =
        layout.seasons.firstOrNull { it.number == season }
            ?.episodes?.firstOrNull { it.numberWithinSeason == episode }
            ?.prints?.any { print -> print.links.any { it.keepable } } ?: false

    /**
     * The local file the Download button plays when it reads "✓
     * Downloaded": a copy of this title already on this device. For a
     * series it is the next episode's copy only — an earlier episode's
     * file must never answer a tap that means "the next one".
     */
    fun downloadedUriForTitle(): String? {
        val state = _uiState.value
        val layout = state.layout ?: return null
        val handles = if (layout.isSeriesLike) {
            val next = nextUnwatchedEpisode(layout, state.episodeProgress) ?: return null
            episodePlayPrint(layout, next.first, next.second)?.links?.map { it.streamId }.orEmpty()
        } else {
            val prints = layout.workPrints +
                layout.seasons.flatMap { season -> season.episodes.flatMap { e -> e.prints } + season.packedPrints }
            prints.flatMap { it.links }.map { it.streamId }
        }
        return handles.firstNotNullOfOrNull { state.downloadedLocalUris[it] }
    }

    /**
     * The Play button's one entry point. The decision tree (§6.2):
     * resume first, then the next unwatched episode for a series, then
     * the ladder for a movie — HLS plays at once on Auto, and any direct
     * file plays at once now (APP-01, Phase 4): the picked rung when the
     * viewer chose one, else the ladder's first-tap rung. The pre-play
     * sheet is gone from this path. Nothing playable leaves the button
     * greyed; this function is only reached while it is enabled.
     */
    fun playPrimary() {
        if (_uiState.value.playStarting) return
        val state = _uiState.value
        // Review RISK-g: resume outranks the band pick on purpose —
        // continue-watching resumes the copy in progress, it does not
        // start a fresh play. The pick steers fresh plays only. The
        // label names the requested band; Data Saver may still cap the
        // actual start rung player-side, where the quality pill shows
        // the real band (PlayerViewModel.armQualityChoices).
        if (state.resume != null && state.resumePlayable) {
            // Audit Detail #1: an explicit Video-row pick plays the
            // resume episode at that quality — the position belongs to
            // the episode, not the print, so resuming at a picked band
            // keeps the same place. No pick (or a pick this episode
            // cannot play) resumes the print as before.
            val resumeLadder = state.resume?.let { ladderForEpisode(it.season, it.episode) }
                ?: LadderForScope.EMPTY
            val picked = state.selectedBand?.takeIf { it != LadderForScope.AUTO }
                ?.let { band ->
                    resumeLadder.options.firstOrNull {
                        it.band == band && it.playsHere && !it.isProviderPage && it.streamId.isNotBlank()
                    }
                }
            beginPlayResolve()
            if (picked != null) {
                playLadder(picked, ladder = resumeLadder, season = state.resume?.season, episode = state.resume?.episode)
            } else {
                playResume()
            }
            return
        }
        val layout = state.layout ?: run {
            _uiState.update { it.copy(actionMessage = "No working link right now. Try again later.") }
            return
        }
        if (layout.isSeriesLike) {
            val next = nextUnwatchedEpisode(layout, state.episodeProgress) ?: run {
                _uiState.update { it.copy(actionMessage = "No working link right now. Try again later.") }
                return
            }
            playEpisodeAtPreferredBand(next.first, next.second)
            return
        }
        val ladder = state.ladder
        val playable = ladder.options.filter { it.playsHere && !it.isProviderPage && it.streamId.isNotBlank() }
        if (playable.isNotEmpty()) {
            // Audit Detail #1: an explicit Video-row pick plays at
            // once — the pick outranks Auto, the same precedence the
            // player gives an explicit tap. Without a pick, the HLS
            // branch below still starts Auto, and the sheet still asks
            // when two or more direct files compete.
            val picked = state.selectedBand?.takeIf { it != LadderForScope.AUTO }
                ?.let { band -> playable.firstOrNull { it.band == band } }
            if (picked != null) {
                beginPlayResolve()
                playLadder(picked)
                return
            }
            if (playable.any { isHlsOption(it) }) {
                // HLS available: play directly on Auto, 1 tap; the
                // quality switches in the player, not here.
                beginPlayResolve()
                playBest()
                return
            }
            // APP-01: the first tap plays at once — the rung the viewer
            // picked, else the ladder's own first-tap rung. playLadder
            // steps a locked rung down and refuses a blank handle, so no
            // new gate logic is needed here.
            // Invariant (review RISK-c): firstTapOption uses the same
            // playsHere / non-provider / non-blank-handle predicate as
            // `playable` above, so when `playable` is non-empty `first`
            // is non-null. If the predicates ever diverge, the null
            // case falls through to the provider / playBest fallback
            // below instead of playing nothing.
            val first = selectedRungFor(ladder, state.selectedBand) ?: firstTapOption(ladder)
            if (first != null) {
                beginPlayResolve()
                playLadder(first)
                return
            }
        }
        // Nothing on the ladder plays here: a provider page still opens,
        // a ladder-less title falls back to its best print, and a title
        // with nothing at all says so.
        val provider = ladder.options.firstOrNull { it.isProviderPage }
        if (provider != null) {
            playLadder(provider)
            return
        }
        beginPlayResolve()
        playBest()
    }

    /**
     * Season quality switch (Dec 2026): play one episode at the band
     * it will play — its own pick, the whole-work pick, then Auto
     * (see [episodePlayBand]). One tap, instant, and the in-player
     * switch is armed with that episode's own rungs (the ladder
     * handed to [playLadder] is the episode's, not the work's).
     * When the episode has no ladder or an HLS stream, the print
     * path plays instead, exactly as before. A series episode with
     * no per-episode ladder at all still plays (the player picks the
     * picture); the in-player switch is armed from the episode ladder
     * inside [playV2Bundle] when one exists, and stays unarmed when
     * it does not — that gap is a known limitation, recorded in the
     * Phase 1 checkpoint.
     */
    fun playEpisodeAtPreferredBand(season: Int, episode: Int) {
        val ladder = ladderForEpisode(season, episode)
        val playable = ladder.options.filter { it.playsHere && !it.isProviderPage && it.streamId.isNotBlank() }
        if (playable.isEmpty() || playable.any { isHlsOption(it) }) {
            beginPlayResolve()
            playEpisode(season, episode)
            return
        }
        // Same invariant as playPrimary (review RISK-c): `first` is
        // non-null whenever `playable` is non-empty; the null case falls
        // through to playEpisode below.
        val band = episodePlayBand(season, episode)
        val first = band?.let { selectedRungFor(ladder, it) } ?: firstTapOption(ladder)
        if (first != null) {
            beginPlayResolve()
            playLadder(first, ladder = ladder, season = season, episode = episode)
            return
        }
        beginPlayResolve()
        playEpisode(season, episode)
    }

    /**
     * Season quality switch (Dec 2026): the band one episode row
     * will play — its own pick, the whole-work pick, then Auto.
     * Null when the episode has no playable rung at all.
     */
    fun episodePlayBand(season: Int, episode: Int): String? {
        val ladder = ladderForEpisode(season, episode)
        return resolveEpisodePlayBand(
            ladder,
            _uiState.value.episodeBandPrefs[season to episode],
            _uiState.value.selectedBand,
            dataSaver,
            onWifi,
        )
    }

    /**
     * Season quality switch (Dec 2026): the short label the episode
     * row's quality chip shows — "720p", or "Auto · 720p" when Auto
     * chose it. Null when the episode has no playable rung: the row
     * shows "No copy" instead.
     */
    fun episodePlayBandLabel(season: Int, episode: Int): String? {
        val ladder = ladderForEpisode(season, episode)
        return episodePlayBandChipLabel(
            ladder,
            _uiState.value.episodeBandPrefs[season to episode],
            _uiState.value.selectedBand,
            dataSaver,
            onWifi,
        )
    }

    /**
     * Season quality switch (Dec 2026): whether the episode has a
     * copy that can be saved — the download icon is veiled when it
     * has none, instead of opening a sheet with nothing in it.
     */
    fun episodeHasDownloadCopy(season: Int, episode: Int): Boolean {
        val ladder = ladderForEpisode(season, episode)
        return ladder.options.any { !it.isProviderPage && it.streamId.isNotBlank() }
    }

    /**
     * Season quality switch (Dec 2026): open the quality sheet for
     * ONE episode — every band that episode has a working link in.
     * A tap on a band plays it and remembers it for that episode
     * (see [playSheetOption]); the row chip then shows the pick.
     * An episode with no playable copy says so and names the next
     * episode that does have one, instead of opening an empty sheet.
     */
    fun openEpisodePlaySheet(season: Int, episode: Int) {
        val ladder = ladderForEpisode(season, episode)
        if (ladder.options.none { it.playsHere && !it.isProviderPage && it.streamId.isNotBlank() }) {
            _uiState.update { it.copy(actionMessage = noCopyMessage(season, episode, forDownload = false)) }
            return
        }
        openSheet(QualitySheetMode.PLAY, ladder, season, episode)
    }

    /**
     * Season quality switch (Dec 2026): the same sheet, for saving
     * instead of playing — every band that episode has a file in.
     * A tap on a band saves it at that band.
     */
    fun openEpisodeDownloadSheet(season: Int, episode: Int) {
        val ladder = ladderForEpisode(season, episode)
        if (ladder.options.none { !it.isProviderPage && it.streamId.isNotBlank() }) {
            _uiState.update { it.copy(actionMessage = noCopyMessage(season, episode, forDownload = true)) }
            return
        }
        openSheet(QualitySheetMode.DOWNLOAD, ladder, season, episode)
    }

    /**
     * Season quality switch (Dec 2026): the message when an episode
     * has no copy — it names the next episode that does, so the
     * viewer is never left at a dead end.
     */
    private fun noCopyMessage(season: Int, episode: Int, forDownload: Boolean): String {
        val next = nextEpisodeWithCopy(_uiState.value.layout, season, episode) { s, e ->
            ladderForEpisode(s, e).options.any {
                if (forDownload) !it.isProviderPage && it.streamId.isNotBlank()
                else it.playsHere && !it.isProviderPage && it.streamId.isNotBlank()
            }
        }
        val verb = if (forDownload) "Nothing to save for" else "Nothing playable on"
        return if (next != null) {
            "$verb S${season} E$episode yet — S${next.first} E${next.second} has a copy."
        } else {
            "$verb S${season} E$episode yet."
        }
    }

    /** Open the quality sheet in one mode, for one ladder and scope. */
    private fun openSheet(
        mode: QualitySheetMode,
        ladder: LadderForScope,
        season: Int?,
        episode: Int?,
        selectedBand: String? = null,
    ) {
        _uiState.update {
            it.copy(
                qualitySheet = QualitySheetState(
                    mode = mode,
                    ladder = ladder,
                    // Review RISK-a: a DOWNLOAD sheet recommends the
                    // viewer's own pick when it is a playable, unlocked
                    // rung on this ladder — the download label already
                    // names the pick, so the sheet must agree with it.
                    // BROWSE keeps the ladder's own recommendation.
                    recommendedBand = if (mode == QualitySheetMode.DOWNLOAD) {
                        downloadRecommendedBand(
                            ladder,
                            _uiState.value.selectedBand,
                            premiumAccess,
                            freeQualityCap,
                        )
                    } else {
                        recommendedBandFor(ladder, mode, premiumAccess, freeQualityCap)
                    },
                    season = season,
                    episode = episode,
                    rows = sheetRowsFor(ladder, mode, premiumAccess, freeQualityCap, selectedBand),
                    title = _uiState.value.post?.let { post -> post.cleanTitle ?: post.title },
                ),
            )
        }
    }

    /**
     * Audit Detail #1 (Nov 2026) + APP-02 (Phase 4): the browse sheet's
     * pick, and a selector chip tapped. AUTO (or a band this scope no
     * longer offers) clears the pick; a locked band answers with the
     * upsell instead of changing the selection — the sheet's own rows
     * already intercept locked taps, so this is the safety net, not the
     * path. The pick is validated against the selector's chips, never
     * trusted blind: a locked or stale band never becomes the selection.
     * The labels republish, so the Video row, the Download button and
     * the next Play tap all read the new pick.
     */
    fun selectQualityBand(band: String) {
        val chips = qualityChipsFor(selectorLadder(), premiumAccess, freeQualityCap)
        _uiState.update { it.copy(qualitySheet = null) }
        if (band == LadderForScope.AUTO) {
            _uiState.update { it.copy(selectedBand = LadderForScope.AUTO) }
            publishPrimaryActions()
            // The band moved, so the download target moved: re-verify for
            // the Auto print (6 Dec 2026 — Download ignored the pick).
            prepareDownloadForDetail()
            return
        }
        val chip = chips.firstOrNull { it.band == band }
        if (chip == null) {
            _uiState.update { it.copy(selectedBand = LadderForScope.AUTO) }
            publishPrimaryActions()
            prepareDownloadForDetail()
            return
        }
        if (chip.isLocked) {
            _uiState.update { it.copy(actionMessage = VipQualityGate.lockedMessage(freeQualityCap)) }
            return
        }
        _uiState.update { it.copy(selectedBand = band) }
        publishPrimaryActions()
        // The band moved, so the download target moved: re-verify for the
        // picked band's print. The in-flight prepare (if any) is
        // cancelled by prepareDownloadForDetail; the button shows
        // "Preparing..." until the new verdict lands.
        prepareDownloadForDetail()
    }

    /** A sheet row tapped in PLAY mode: close the sheet, start the copy. */
    fun playSheetOption(option: QualityOption) {
        val sheet = _uiState.value.qualitySheet ?: return
        _uiState.update { it.copy(qualitySheet = null) }
        // Season quality switch (Dec 2026): a band picked from an
        // episode's own sheet is that episode's pick from now on —
        // the row chip shows it, and the next row tap plays it. The
        // PLAY sheet is only ever opened for one episode (see
        // [openEpisodePlaySheet]), so the sheet always carries that
        // episode's scope; a movie never opens a PLAY sheet.
        val season = sheet.season
        val episode = sheet.episode
        if (season != null && episode != null) {
            _uiState.update { state ->
                state.copy(episodeBandPrefs = state.episodeBandPrefs + ((season to episode) to option.band))
            }
        }
        if (option.isProviderPage) {
            playLadder(option, ladder = sheet.ladder, season = sheet.season, episode = sheet.episode)
            return
        }
        beginPlayResolve()
        playLadder(option, ladder = sheet.ladder, season = sheet.season, episode = sheet.episode)
    }

    /** A sheet row tapped in DOWNLOAD mode: close the sheet, start the keep. */
    fun downloadSheetOption(option: QualityOption) {
        _uiState.update { it.copy(qualitySheet = null) }
        keepRung(option)
    }

    /** The sheet dismissed without choosing: nothing started. */
    fun dismissQualitySheet() {
        _uiState.update { it.copy(qualitySheet = null) }
    }

    /**
     * APP-02 (Phase 4): the scope the quality selector (and its browse
     * sheet) describe — the next unwatched episode's ladder for a series,
     * the whole work's for a movie. UNGATED on purpose: [VipQualityGate.gate]
     * removes premium bands, and a locked band must stay visible (greyed,
     * never hidden) in the selector, so the chips are built from the ladder
     * before the gate. When the episode ladder is empty, the whole-work
     * ladder — empty for a multi-episode series by design, never another
     * episode's links.
     */
    private fun selectorLadder(): LadderForScope {
        val groups = rawDetail?.optionGroups ?: return LadderForScope.EMPTY
        val layout = _uiState.value.layout
        if (layout?.isSeriesLike == true) {
            val next = nextUnwatchedEpisode(layout, _uiState.value.episodeProgress)
            if (next != null) {
                val episode = QualityLadder.forNumberedScope(groups, next.first, next.second)
                if (!episode.isEmpty) return episode
            }
        }
        return QualityLadder.forNumberedScope(groups, null, null)
    }

    /**
     * APP-02: a selector chip (or browse-sheet row) tapped. A locked band
     * answers with the upsell line and changes nothing — the tap never
     * silently steps down to a free copy the viewer did not choose. Any
     * other band becomes the selection: Play and Download act on it from
     * now on. Nothing starts here.
     */

    /** APP-02: a browse-sheet row tapped — pick the band, close the sheet, start nothing. */
    fun selectSheetQuality(option: QualityOption) {
        _uiState.update { it.copy(qualitySheet = null) }
        selectQualityBand(option.band)
    }

    /** APP-02: open the browse sheet — the same scope as the chips, for picking only. */
    fun openQualityBrowseSheet() {
        val state = _uiState.value
        val layout = state.layout
        var season: Int? = null
        var episode: Int? = null
        if (layout?.isSeriesLike == true) {
            nextUnwatchedEpisode(layout, state.episodeProgress)?.let { (s, e) ->
                season = s
                episode = e
            }
        }
        openSheet(QualitySheetMode.BROWSE, selectorLadder(), season, episode)
    }

    /**
     * A locked (VIP) row tapped in the quality sheet. There is no
     * dedicated VIP upgrade sheet in the app yet, so the tap closes
     * the sheet and the existing upsell line answers instead — the
     * locked row is never hidden, and the tap never silently steps
     * down to a free copy the viewer did not choose.
     */
    fun onLockedQualityRow() {
        _uiState.update {
            it.copy(
                qualitySheet = null,
                actionMessage = VipQualityGate.lockedMessage(freeQualityCap),
            )
        }
    }

    /**
     * The Download button's one entry point. A title already on this
     * device plays its saved file, never a new download. An active
     * download for this title owns the tap instead — pause a moving
     * one, resume or retry a stopped one — so the morphing button is
     * the control, not a second sheet. Otherwise the Download sheet
     * decides (§6.3), with the 2829 guard intact: a failed load
     * retries, a missing verdict re-fires the prepare, a no-copy
     * verdict says so — none of those paths ever shows a progress
     * state, because there is no download to show.
     */
    fun onDownloadPrimary() {
        val state = _uiState.value
        if (state.kidsMode) {
            _uiState.update { it.copy(actionMessage = "Downloads are locked in Kids Mode.") }
            return
        }
        val uri = state.downloadedUri
        if (uri != null) {
            // Reverse reuse (8 Dec 2026): the Download button's local play carries
            // the resume too — the file is the next episode's (series) or the
            // whole work's (movie), and the resume names that same episode, so
            // the position applies. Before this the tap always started at 0:00
            // even while a stream resume existed.
            val layout = state.layout
            val next = layout?.takeIf { it.isSeriesLike }
                ?.let { nextUnwatchedEpisode(it, state.episodeProgress) }
            val startMs = localPlayStartMs(state.resume, next?.first, next?.second)
            viewModelScope.launch {
                _navEvents.emit(
                    DetailNavigationEvent.PlayLocal(
                        uri,
                        state.post?.let { it.cleanTitle ?: it.title } ?: "Stream",
                        startMs,
                    ),
                )
            }
            return
        }
        // Spacious progress lane: the active download owns the tap.
        // PLAY_LOCAL cannot happen here (a landed file with a URI
        // returned above); NONE falls through to the sheet.
        when (detailDownloadActionFor(state.downloadProgress, hasLocalUri = false)) {
            DetailDownloadAction.PAUSE -> {
                pauseActiveDownload()
                return
            }
            DetailDownloadAction.RESUME, DetailDownloadAction.RETRY -> {
                resumeActiveDownload()
                return
            }
            DetailDownloadAction.PLAY_LOCAL, DetailDownloadAction.NONE -> Unit
        }
        openDownloadSheet()
    }

    /**
     * Spacious progress lane: pause the active download for this
     * title, in place. Observe-only: the repository and the service
     * own the pause, this only asks for it — the ledger's next emit
     * paints the paused state.
     */
    fun pauseActiveDownload() {
        val progress = _uiState.value.downloadProgress ?: return
        deviceDownloads.requestPause(progress.id)
    }

    /**
     * Spacious progress lane: resume (or retry) the stopped download
     * for this title. The outcome answers mirror the Downloads
     * screen's (DL-7): a tap that starts nothing must say why — an
     * exhausted row and a failed re-resolve both get a plain-words
     * message instead of a row sitting unchanged. Offline is answered
     * before the call, by the probe.
     */
    fun resumeActiveDownload() {
        val progress = _uiState.value.downloadProgress ?: return
        viewModelScope.launch {
            if (connectivityProbe.current() == NetworkClass.NONE) {
                _uiState.update {
                    it.copy(actionMessage = "No connection — check Wi-Fi/mobile data and retry.")
                }
                return@launch
            }
            when (deviceDownloads.requestResume(progress.id)) {
                DeviceResumeOutcome.Exhausted ->
                    _uiState.update {
                        it.copy(actionMessage = "No tries left — remove this download and try again.")
                    }
                DeviceResumeOutcome.ResolveFailed ->
                    _uiState.update {
                        it.copy(actionMessage = "Couldn't reach the server just now — try again.")
                    }
                DeviceResumeOutcome.Started, DeviceResumeOutcome.NotResumable -> Unit
            }
        }
    }

    /**
     * The Download sheet. A movie: one keepable quality starts at once
     * (1 tap), two or more open the quality rows (2 taps). A series:
     * the next episode and the whole season instead of quality rows —
     * the rows name their own quality, so no second choice is needed.
     *
     * Verified-only downloads (Dec 2026): the sheet only ever opens
     * from a prepare verdict, and its quality rows are the prepare's
     * own qualities — never the ladder's unverified options. The button
     * is disabled in every other state, except one: a failed reload
     * keeps the last good layout, so the legacy rules still enable the
     * button while the verdict is NotStarted — the guard below is the
     * recovery for that state (retry the load, re-fire the prepare, or
     * say there is no copy), never a silent return. The sheet must
     * never fall back to the old unverified path, not even when the
     * verified list is somehow empty. The whole-season row is the one deliberate
     * exception: a season spans many releases, and a single-release
     * prepare cannot verify it, so it still downloads episode by
     * episode through the existing keep routing. Season-scope prepare
     * (Dec 2026) now verifies the season: when the next episode has no
     * verified copy but a later episode does, the verdict is Ready for
     * the season, the sheet offers the whole season, and the
     * next-episode row is withheld — a fallback episode's qualities
     * must never be offered as the next episode's.
     */
    fun openDownloadSheet() {
        val state = _uiState.value
        val layout = state.layout ?: run {
            _uiState.update { it.copy(actionMessage = "Nothing to save for this title.") }
            return
        }
        // Detail-load follow-up (7 Dec 2026): the guard here used to be
        // a bare `as? Ready ?: return` — a Download tap on a page whose
        // reload had failed died there with no feedback at all, because
        // the reload reset the verdict to NotStarted while the kept
        // layout left the button enabled (three dead taps on the
        // build-2826 device proof, on a page showing "Showing saved
        // details"). A tap never silently dies now: it retries the
        // failed load, re-fires a missing prepare, or says there is no
        // verified copy. The comment above the old guard claimed the
        // button is disabled in every other state — that is false for a
        // failed reload, which is exactly the state this fixes.
        when (downloadTapAction(state.downloadPrepare, state.error != null)) {
            DownloadTapAction.OPEN_SHEET -> Unit
            DownloadTapAction.RETRY_LOAD -> {
                _uiState.update { it.copy(actionMessage = DOWNLOAD_TAP_RETRY_LOAD_MESSAGE) }
                loadDetail()
                return
            }
            DownloadTapAction.SHOW_NO_COPY -> {
                _uiState.update { it.copy(actionMessage = DOWNLOAD_TAP_NO_COPY_MESSAGE) }
                return
            }
            DownloadTapAction.REPREPARE -> {
                _uiState.update { it.copy(actionMessage = DOWNLOAD_TAP_REPREPARE_MESSAGE) }
                prepareDownloadForDetail()
                return
            }
        }
        // The when above returned for every non-Ready verdict, so the
        // verdict here is Ready.
        val ready = state.downloadPrepare as DownloadPrepareState.Ready
        // Lane 3 (7 Dec 2026): the verified ladder also carries the v2
        // ladder rung's runner-ups per band (same scope the Video row
        // uses — the next episode for a series, the whole work otherwise),
        // so the tap-time keep can prefer a resumable copy. Without them
        // the choice had no candidate and every resume restarted.
        val verifiedLadder = verifiedDownloadLadder(
            ready.qualities,
            backupsByBand = selectorLadder().options.associate { it.band to it.backupHandles },
        )
        if (layout.isSeriesLike) {
            val next = nextUnwatchedEpisode(layout, state.episodeProgress) ?: run {
                _uiState.update { it.copy(actionMessage = "Nothing to save for this title.") }
                return
            }
            val season = layout.seasons.firstOrNull { it.number == next.first } ?: run {
                _uiState.update { it.copy(actionMessage = "Nothing to save for this title.") }
                return
            }
            // The next-episode row saves a VERIFIED quality: the ladder
            // it reads from is the prepare answer, not the episode's
            // unverified ladder. Season-scope prepare: the row is only
            // offered when the next episode itself verified — a
            // fallback episode's qualities must never be offered as
            // the next episode's. (A verdict with no episode predates
            // the season scope and keeps the old behaviour.)
            val ladder = verifiedLadder
            val plan = seasonKeepPlan(season, premiumAccess, freeQualityCap)
            // Review RISK-a: the next-episode row saves the viewer's
            // picked band when it is playable and unlocked here, else
            // the ladder's own recommendation — same rule as openSheet.
            val band = downloadRecommendedBand(ladder, _uiState.value.selectedBand, premiumAccess, freeQualityCap)
            val option = band?.let { ladder.optionFor(it) } ?: ladder.autoOption
            val nextRow = if (ready.verifiedEpisode != null && ready.verifiedEpisode != next) {
                null
            } else {
                option?.let {
                    SeriesDownloadRow(
                        kind = SeriesDownloadKind.NEXT_EPISODE,
                        label = "Next episode",
                        detail = "S${next.first} E${next.second} · ${bandDisplayName(it.band)}" +
                            (it.sizeBytes?.takeIf { bytes -> bytes > 0 }?.let { bytes -> " · ${QualityOption.formatBytes(bytes)}" } ?: ""),
                    )
                }
            }
            val wholeRow = if (plan.items.isEmpty()) {
                null
            } else {
                SeriesDownloadRow(
                    kind = SeriesDownloadKind.WHOLE_SEASON,
                    label = "Whole season",
                    detail = seasonKeepConfirmLine(
                        PendingSeasonKeep(season.number, plan.items, plan.lockedCount, plan.totalSizeBytes),
                        wifiOnlyDownloads,
                    ),
                )
            }
            if (nextRow == null && wholeRow == null) {
                _uiState.update { it.copy(actionMessage = "Nothing to save for this title.") }
                return
            }
            _uiState.update {
                it.copy(
                    qualitySheet = QualitySheetState(
                        mode = QualitySheetMode.DOWNLOAD,
                        ladder = ladder,
                        recommendedBand = band,
                        season = next.first,
                        episode = next.second,
                        nextEpisodeRow = nextRow,
                        wholeSeasonRow = wholeRow,
                        wholeSeasonNumber = next.first,
                        title = state.post?.let { post -> post.cleanTitle ?: post.title },
                    ),
                )
            }
            return
        }
        val ladder = verifiedLadder
        val keepable = ladder.options.filter { !it.isProviderPage && it.streamId.isNotBlank() }
        if (keepable.isEmpty()) {
            // Unreachable by construction — Ready always carries at least
            // one verified quality, and every verified option is
            // keepable — but a sheet with nothing to offer must never
            // fall back to the old unverified path (no dead-end print,
            // no ladder), so it closes silently instead.
            return
        }
        if (keepable.size == 1) {
            keepRung(keepable.first())
            return
        }
        openSheet(QualitySheetMode.DOWNLOAD, ladder, null, null)
    }

    /**
     * Season quality switch (Dec 2026): a series row tapped in the
     * Download sheet. Neither row downloads at once any more — each
     * opens the band choice, so the viewer picks the quality instead
     * of the app forcing one. "Next episode" opens the episode
     * DOWNLOAD sheet on the sheet's own verified ladder (the prepare
     * answer, not the episode's unverified ladder); "Whole season"
     * opens the batch sheet for the season (one band for every
     * episode, see [openDownloadSeasonSheet]).
     */
    fun downloadSeriesRow(kind: SeriesDownloadKind) {
        val sheet = _uiState.value.qualitySheet ?: return
        _uiState.update { it.copy(qualitySheet = null) }
        when (kind) {
            SeriesDownloadKind.NEXT_EPISODE -> {
                val season = sheet.season ?: return
                val episode = sheet.episode ?: return
                if (sheet.ladder.options.none { !it.isProviderPage && it.streamId.isNotBlank() }) {
                    _uiState.update { it.copy(actionMessage = "Nothing to save for this episode.") }
                    return
                }
                openSheet(QualitySheetMode.DOWNLOAD, sheet.ladder, season, episode)
            }
            SeriesDownloadKind.WHOLE_SEASON -> {
                val number = sheet.wholeSeasonNumber ?: return
                val season = _uiState.value.layout?.seasons?.firstOrNull { it.number == number } ?: return
                openDownloadSeasonSheet(season)
            }
        }
    }

    /**
     * Batch download (Phase 1): the episodes the viewer ticked in the
     * episode sheet, at one quality. The sheet offers only the bands
     * every ticked episode has a copy in — a band missing from one
     * episode is not offered, so the batch never starts half a season.
     */
    fun openBatchDownloadSheet(targets: List<BatchEpisodeTarget>) {
        if (targets.isEmpty()) return
        val ladders = targets.map { ladderForEpisode(it.season, it.episode) }
        val bands = SHEET_BAND_ORDER.filter { band ->
            ladders.all { ladder ->
                ladder.options.any { it.band == band && it.streamId.isNotBlank() && !it.isProviderPage }
            }
        }
        if (bands.isEmpty()) {
            _uiState.update { it.copy(actionMessage = "These episodes have no quality in common to save.") }
            return
        }
        // Season quality switch (Dec 2026): the batch opens
        // pre-selected on 720p — pulled down to 480p on mobile data
        // with Data Saver on, because a multi-episode download is
        // the heaviest thing the app does. The viewer can still pick
        // any band in the sheet; this is only the default.
        val recommended = batchRecommendedBand(bands, dataSaver, onWifi) ?: bands.first()
        _uiState.update {
            it.copy(
                qualitySheet = QualitySheetState(
                    mode = QualitySheetMode.DOWNLOAD,
                    ladder = LadderForScope.EMPTY,
                    recommendedBand = recommended,
                    batchEpisodes = targets,
                    batchBands = bands,
                    title = _uiState.value.post?.let { post -> post.cleanTitle ?: post.title },
                ),
            )
        }
    }

    /** Start the ticked episodes at one quality, and say how many started. */
    fun startBatchDownload(band: String) {
        val sheet = _uiState.value.qualitySheet ?: return
        val targets = sheet.batchEpisodes ?: return
        _uiState.update { it.copy(qualitySheet = null) }
        if (_uiState.value.kidsMode) {
            _uiState.update { it.copy(actionMessage = "Downloads are locked in Kids Mode.") }
            return
        }
        // Data Saver mode (Dec 2026): Wi-Fi preference — the batch no
        // longer refuses outright. The target (HLS engine vs device file)
        // is only known per episode, after the metadata ask, and the two
        // targets differ: an HLS episode still refuses on mobile data
        // (the engine has no deferral), while a device-file episode is
        // enqueued and the download service defers it to Wi-Fi. The
        // per-episode gate lives in the loop below, after routing.
        val deferring = DataSaver.wifiOnlyBlocks(wifiOnlyDownloads, onWifi)
        viewModelScope.launch {
            var started = 0
            var refused = 0
            var spaceBlocked: FreeSpaceVerdict.NotEnough? = null
            // Frame-audit D1: the first download this batch started, so
            // the live banner can track it.
            var firstStarted: Pair<String, String>? = null
            for (target in targets) {
                val ladder = ladderForEpisode(target.season, target.episode)
                val option = ladder.optionFor(band) ?: ladder.autoOption
                if (option == null || isLocked(option) || option.isProviderPage) {
                    refused++
                    continue
                }
                val title = downloadWorkTitle(_uiState.value.post)
                // 1-21: the same one-ask decision keep() makes per copy —
                // a playlist primary is substituted with the first runner-up
                // that resolves to a file, so the episode lands in
                // MediaStore instead of the keep engine.
                val choice = resolveKeepChoice(option.streamId, option.backupHandles)
                if (choice.target == KeepTarget.EngineHls) {
                    // Data Saver mode (Dec 2026): an HLS episode still
                    // refuses on mobile data — the engine has no deferral.
                    if (deferring) {
                        refused++
                        continue
                    }
                    if (keepViaEngine(choice.handle, option.title, title, choice.sizeBytes, choice.resumable, quiet = true)) {
                        started++
                    } else {
                        refused++
                    }
                    continue
                }
                when (val room = deviceFileRoom(choice.sizeBytes)) {
                    is FreeSpaceVerdict.NotEnough -> {
                        if (spaceBlocked == null) spaceBlocked = room
                        refused++
                        continue
                    }
                    is FreeSpaceVerdict.Ok -> Unit
                }
                // D10: the detail post's own poster rides along, so the
                // device-file row paints real art. The rung's own
                // runner-ups ride along too (3 Dec 2026): a retry after a
                // transport stall fails over to the next copy for this
                // quality instead of re-trying the same stalled one.
                // Reuse-proven-play-link (Dec 2026): the descriptor the
                // resolve above already fetched rides along, so the tap
                // costs one metadata ask instead of two.
                when (deviceDownloads.enqueue(choice.handle, title, option.title, _uiState.value.post?.posterUrl, choice.remainingBackups, resolvedMeta = choice.meta)) {
                    is DeviceDownloadResult.Enqueued -> {
                        started++
                        if (firstStarted == null) firstStarted = choice.handle to option.title
                    }
                    is DeviceDownloadResult.NeedsPermission -> {
                        _navEvents.emit(DetailNavigationEvent.DownloadNeedsPermission)
                        return@launch
                    }
                    is DeviceDownloadResult.Refused -> refused++
                }
            }
            val blocked = spaceBlocked
            when {
                started > 0 -> {
                    _uiState.update {
                        it.copy(
                            actionMessage = if (deferring) {
                                // Data Saver mode (Dec 2026): the queued
                                // episodes wait for Wi-Fi — they are queued,
                                // not downloading yet.
                                if (refused > 0) {
                                    "$started of ${targets.size} episodes queued — will download on Wi-Fi."
                                } else {
                                    "${targets.size} episodes queued — will download on Wi-Fi."
                                }
                            } else if (refused > 0) {
                                "$started of ${targets.size} episodes started downloading."
                            } else {
                                "${targets.size} episodes started downloading."
                            },
                            snackbarActionLabel = "See downloads",
                            snackbarAction = SnackbarAction.SEE_DOWNLOADS,
                        )
                    }
                    // Frame-audit D1: the live banner tracks the first
                    // download of the batch.
                    firstStarted?.let { (handle, label) -> armDownloadBanner(handle, label) }
                }
                blocked != null -> {
                    _uiState.update {
                        it.copy(
                            actionMessage = notEnoughSpaceMessage(blocked.neededBytes, blocked.freeBytes),
                            snackbarActionLabel = "Free space",
                            snackbarAction = SnackbarAction.SEE_DOWNLOADS,
                        )
                    }
                }
                refused > 0 -> {
                    _uiState.update { it.copy(actionMessage = "These episodes could not start downloading.") }
                }
            }
        }
    }

    /** The season screen's Play Season: the next unwatched episode, 1 tap. */
    fun playSeason(seasonNumber: Int) {
        if (_uiState.value.playStarting) return
        val layout = _uiState.value.layout ?: return
        val next = nextUnwatchedEpisode(layout, _uiState.value.episodeProgress, seasonNumber) ?: run {
            _uiState.update { it.copy(actionMessage = "No working link right now. Try again later.") }
            return
        }
        playEpisodeAtPreferredBand(next.first, next.second)
    }

    /** The season screen's Play Season label: the next episode's quality, when one is named. */
    fun seasonPlayLabel(seasonNumber: Int): String {
        val layout = _uiState.value.layout ?: return "Play Season"
        val next = nextUnwatchedEpisode(layout, _uiState.value.episodeProgress, seasonNumber)
        val band = next?.let {
            ladderForEpisode(it.first, it.second)
                .let { ladder -> ladder.effectiveAutoBand ?: ladder.autoBand }
                ?: episodePlayPrint(layout, it.first, it.second)?.resolution?.wire
        }
        return seasonPlayLabelFor(next, band)
    }

    /**
     * The season screen's "Download an episode" sheet rows: one per
     * episode that has a file, with the size the server named (never
     * invented) and whether the episode is already on this device.
     */
    fun episodeDownloadRows(seasonNumber: Int): List<EpisodeDownloadRow> {
        val state = _uiState.value
        val layout = state.layout ?: return emptyList()
        val season = layout.seasons.firstOrNull { it.number == seasonNumber } ?: return emptyList()
        return season.episodes.mapNotNull { episode ->
            val number = episode.numberWithinSeason
            if (episode.prints.isEmpty()) return@mapNotNull null
            val print = episodePlayPrint(layout, seasonNumber, number)
            val ladder = ladderForEpisode(seasonNumber, number)
            val size = ladder.autoOption?.sizeBytes?.takeIf { it > 0 }
                ?: print?.sizeBytes?.takeIf { it > 0 }
            val downloaded = print?.links?.any { link ->
                state.downloadedHandles.contains(link.streamId)
            } ?: false
            EpisodeDownloadRow(seasonNumber, number, size, downloaded)
        }
    }

    /** A dimmed tile tapped: say so in plain words, instead of doing nothing. */
    /**
     * Season quality switch (Dec 2026): a dimmed tile tap — the
     * episode has no working copy. When the season is known, the
     * message names the next episode that does have one, so the
     * viewer is never left at a dead end.
     */
    fun onUnplayableEpisodeTapped(episode: Int, season: Int? = null) {
        val message = if (season != null) {
            noCopyMessage(season, episode, forDownload = false)
        } else {
            "Episode $episode has no working copy."
        }
        _uiState.update { it.copy(actionMessage = message) }
    }

    /** [Try again] on the dead end: reload this title. */
    fun tryAgainPlay() = loadDetail()

    /** The snackbar's action button: open the Downloads screen. */
    fun onSnackbarAction() {
        if (_uiState.value.snackbarAction == SnackbarAction.SEE_DOWNLOADS) {
            viewModelScope.launch { _navEvents.emit(DetailNavigationEvent.OpenDownloads) }
        }
    }

    /**
     * The Play guard ends when the detail comes back — a failed
     * playback must never leave the button reading "Starting…". The
     * screen calls this on resume.
     */
    fun clearPlayStarting() {
        endPlayResolve()
    }

    /**
     * DT-1: a Play tap was accepted — the button reads the stage, and
     * the arc fills to the first real stage (local staging done).
     */
    private fun beginPlayResolve() {
        _uiState.update {
            it.copy(
                playStarting = true,
                playProgress = playResolveProgress(PlayResolveStage.PREPARING),
                playStage = playResolveStageLabel(PlayResolveStage.PREPARING),
            )
        }
    }

    /**
     * DT-1: publish a later stage — only while a Play tap is in flight,
     * so a stray call can never paint progress on an idle button.
     */
    private fun advancePlayResolve(stage: PlayResolveStage) {
        if (!_uiState.value.playStarting) return
        _uiState.update {
            it.copy(
                playProgress = playResolveProgress(stage),
                playStage = playResolveStageLabel(stage),
            )
        }
    }

    /**
     * DT-1: the Play tap is over — played, refused, or failed. The
     * progress and the stage clear with the guard, so the button can
     * never sit on a stale arc.
     */
    private fun endPlayResolve() {
        _uiState.update { it.copy(playStarting = false, playProgress = null, playStage = null) }
    }

    /**
     * DT-3: the episode row's season — a chip tap overrides the default
     * (next episode's season) until the title reloads.
     */
    fun selectEpisodeRowSeason(season: Int) {
        episodeRowSeasonUserPicked = true
        _uiState.update { it.copy(episodeRowSeason = season) }
    }

    /**
     * The device-file free-space check. The file needs its own size
     * plus a 500 MB floor; when the server named no size, only the
     * floor is checked. A storage read that fails assumes room — the
     * download's own failure is the honest answer then, not a false
     * "not enough space".
     */
    private fun deviceFileRoom(sizeBytes: Long?): FreeSpaceVerdict =
        freeSpaceVerdictFor(externalFreeBytes(), sizeBytes)

    private fun externalFreeBytes(): Long = runCatching {
        val dir = appContext.getExternalFilesDir(null) ?: return Long.MAX_VALUE
        StatFs(dir.path).availableBytes
    }.getOrDefault(Long.MAX_VALUE)

    private fun observeFavorite() {
        if (resolvedPostId <= 0) return
        viewModelScope.launch {
            favoritesRepository.isFavorite(resolvedPostId).collect { fav ->
                _uiState.update { it.copy(isFavorite = fav) }
            }
        }
    }

    /** E2 slice 2: the bell's state, from the follow list, keyed by the work's handle. */
    private fun observeFollowed(workRef: String?) {
        val ref = workRef?.takeIf { it.isNotBlank() } ?: return
        viewModelScope.launch {
            followedSeriesRepository.isFollowed(ref).collect { followed ->
                _uiState.update { it.copy(isFollowed = followed) }
            }
        }
    }

    /**
     * E2 slice 2: the "Notify me" bell. Following seeds the last-seen
     * scope from this detail (see [FollowedSeriesRepository.follow]), so
     * the episodes already on the page are never announced as new; the
     * daily worker then watches for anything strictly newer. A title
     * with no handle cannot be followed — the bell is hidden there, so
     * this guard is the second line, not the first.
     */
    fun toggleFollow() {
        val detail = _uiState.value.post ?: return
        if (detail.workRef.isNullOrBlank()) {
            _uiState.update { it.copy(actionMessage = "Could not follow this title right now.") }
            return
        }
        viewModelScope.launch {
            val isNowFollowed = followedSeriesRepository.toggleFollow(detail)
            _uiState.update {
                it.copy(
                    isFollowed = isNowFollowed,
                    actionMessage = if (isNowFollowed) {
                        "You'll be notified about new episodes"
                    } else {
                        "Notifications off for this series"
                    },
                )
            }
        }
    }

    /** REA #2: the thumbs vote for this work's handle, like [observeFollowed]. */
    private fun observeTitleFeedback(workRef: String?) {
        val ref = workRef?.takeIf { it.isNotBlank() } ?: return
        viewModelScope.launch {
            titleFeedbackRepository.thumbFor(ref).collect { thumb ->
                _uiState.update { it.copy(titleThumb = thumb ?: 0) }
            }
        }
    }

    /**
     * REA #2: tap a thumb to vote; tap the same thumb again to clear it.
     * The state paints the returned vote at once, and the Flow above
     * keeps it in sync afterwards. A title with no handle cannot be
     * voted on — the row is hidden there, so this guard is the second
     * line, not the first.
     */
    fun setTitleThumb(thumb: Int) {
        val ref = _uiState.value.post?.workRef?.takeIf { it.isNotBlank() } ?: return
        viewModelScope.launch {
            val next = titleFeedbackRepository.toggleThumb(ref, thumb)
            _uiState.update { it.copy(titleThumb = next) }
        }
    }

    /**
     * Appetize FAILED 2 (2026-11-12) — the detail fetch, retried.
     *
     * The first load failed and a manual Retry always loaded fully, so the
     * load retries itself: up to [DETAIL_LOAD_MAX_ATTEMPTS] attempts for a
     * transient error ([isTransientDetailError]), and one retry of a null
     * detail ([DETAIL_LOAD_NULL_RETRIES]) — the v2 path swallows HTTP/IO
     * failures into null inside the repository, and the v1 path answers
     * null when the server sends no detail or the call could not be
     * asked, so a null is the only shape those failures take there. A
     * 429/503 on the v1 path throws instead (DT-8, Dec 2026) and
     * retries through the transient branch. A cancelled load is not a
     * failed load: the [CancellationException] is rethrown so the
     * coroutine ends cancelled instead of painting an error over a
     * screen the viewer already left.
     */
    private suspend fun fetchDetailWithRetry(): PostDetail? {
        var nullRetries = 0
        var attempt = 0
        while (true) {
            attempt++
            try {
                // Phase 7 (M1): a v2 row opens through the v2 detail route —
                // the work id is the only key it has. The repository bridges
                // the work_ref back to a v1 post for cast + season art, and
                // the returned detail carries that post id (0 when the bridge
                // found no post: the title still loads, but nothing may write
                // a Room row under id 0).
                val detail = if (workId >= 0) {
                    // Gap A2 follow-up: the bridge warm below used to carry no
                    // audio word, so the warmed auto tier could be a different
                    // audio than the ladder Play presses. Name the preferred
                    // audio here too, exactly as the v1 path does.
                    when (val res = catalogRepository.fetchWorkDetailV2(workId, audio = detailWarmAudio(userRegion))) {
                        is V2DetailResult.Found -> res.detail
                        V2DetailResult.Unavailable -> null
                        is V2DetailResult.TransientFailure -> throw res.error
                    }
                } else {
                    // Audit #1: warm the auto tier on detail open and name
                    // the preferred audio, so the Play press answers from
                    // the resolved cache and the ladder leads with the
                    // viewer's language.
                    catalogRepository.getPostDetail(
                        postId,
                        warm = true,
                        audio = detailWarmAudio(userRegion),
                    )
                }
                if (detail != null) return detail
                if (nullRetries < DETAIL_LOAD_NULL_RETRIES) {
                    nullRetries++
                    delay(detailLoadBackoffMs(attempt))
                    continue
                }
                return null
            } catch (ex: CancellationException) {
                throw ex
            } catch (ex: Exception) {
                // Diagnostics overhaul (2026-11-29): remember what this
                // attempt died of, so a retry that then answers with zero
                // releases can say the load fought the network instead of
                // silently claiming the title has no versions. A
                // non-transient error still throws below, with the
                // failure remembered for the same reason.
                lastLoadFailure = classifyApiCall(null, ex, 0L)
                if (attempt >= DETAIL_LOAD_MAX_ATTEMPTS || !isTransientDetailError(ex)) throw ex
                delay(detailLoadBackoffMs(attempt))
            }
        }
    }

    /**
     * MX #7 — Kids Lock: refuse a title. Everything that names it leaves
     * the state — post, optimistic header, fallback row, similar titles,
     * layout — so the screen's blocked branch has nothing to leak through.
     * The error stays null: a blocked title is not a failed load, and the
     * screen must not offer a retry that can only block again.
     */
    private fun blockDetail() {
        _uiState.update {
            it.copy(
                post = null,
                optimisticDetail = null,
                fallbackPost = null,
                similarTitles = emptyList(),
                layout = null,
                isLoading = false,
                error = null,
                kidsBlocked = true,
            )
        }
    }

    fun loadDetail() {
        // 2-button detail (Nov 2026): a new title (or a [Try again]) ends
        // any in-flight Play guard and closes the sheet — a stale
        // "Starting…" or a sheet for the old title must never survive
        // the reload.
        // Review RISK-f: selectedBand is intentionally NOT reset here.
        // A reload is the same title, so the pick stands; a new title
        // gets a new ViewModel (hiltViewModel per destination), and
        // publishPrimaryActions re-validates the band against the new
        // ladder on every publish anyway.
        _uiState.update { it.copy(playStarting = false, playProgress = null, playStage = null, qualitySheet = null) }
        if (postId < 0 && workId < 0) {
            _uiState.update { it.copy(isLoading = false, error = "This title could not be opened.") }
            return
        }
        viewModelScope.launch {
            // MX #7 — Kids Lock: read the mode up front, from the store, not
            // the state — the collector above may not have delivered yet, and
            // the optimistic header below must not flash a title the mode
            // forbids while the fetch is in flight.
            // Detail-crash hardening (2026-11-28): this read used to sit
            // bare before the try below — the only unguarded suspend call on
            // the Detail-open path. A DataStore read throws only on a
            // corrupt/unreadable file, but a throw here escaped the launch
            // uncaught and killed the process with no error state and no
            // Retry. A failed read is "kids mode off" now; the fetch below
            // still runs inside its own try.
            val kidsOn = runCatching { settingsRepository.kidsModeActive.first() }
                .getOrDefault(false)
            _uiState.update { it.copy(kidsMode = kidsOn) }
            // Diagnostics overhaul (2026-11-29): a new load starts with
            // no remembered failure — a stale one would blame the
            // network for a title this load never struggled with.
            lastLoadFailure = null
            // Feel-instant S4: paint the header at once, from the list row
            // this process already holds — the tap answers within a frame,
            // and the warm + fetch below only ever fill the body. A row the
            // cache never held (a deep link, a cold start straight to
            // detail) paints the skeleton exactly as before.
            val optimistic = catalogRepository.cachedPost(postId, workId)
                ?.let(::optimisticDetailFromPost)
                ?.takeIf { !kidsOn || KidsLock.isKidAppropriate(it) }
            _uiState.update {
                it.copy(
                    isLoading = true, error = null, fallbackPost = null,
                    optimisticDetail = optimistic,
                    // MX #7: a reload after the mode turned off clears the
                    // block — the title is loading again, not still refused.
                    kidsBlocked = false,
                    // Verified-only downloads (Dec 2026): a reload starts
                    // with no verdict — a stale Ready from the previous
                    // title must never enable the button (or its picker)
                    // for this title before its own prepare answers.
                    downloadPrepare = DownloadPrepareState.NotStarted,
                )
            }
            // The covered release goes with the verdict: the reload's own
            // prepare names it again, and a stale id must never satisfy
            // the re-prepare check for the new title.
            downloadPreparedReleaseId = null
            try {
                // Session 153: warm the connection once before the first detail
                // call — a cold pool can fail the first tap before any byte
                // leaves the device. Bounded and silent: a slow warm must never
                // hold the detail back, it only ever helps it. Session 155:
                // the warm sits inside the try now, so a warm that ever throws
                // (it is runCatching-guarded and should not) lands on the same
                // error path as the detail call instead of escaping the
                // coroutine and leaving the screen loading with no error.
                withTimeoutOrNull(3_000) { catalogRepository.warmConnectionIfNeeded() }
                val detail = fetchDetailWithRetry()
                if (detail != null) {
                    // MX #7 — Kids Lock: the fetch is the backstop — a title
                    // that fails the rule never reaches the screen, however
                    // it was opened (deep link, stale row, cold start).
                    if (kidsOn && !KidsLock.isKidAppropriate(detail)) {
                        blockDetail()
                        return@launch
                    }
                    // Wide art only: a portrait poster cropped into a 16:9 still looks broken,
                    // so it is used just when the catalog has no backdrop at all.
                    val artwork = detail.backdropList.ifEmpty {
                        listOfNotNull(detail.posterUrl?.takeIf(String::isNotBlank))
                    }
                    val layout = ReleaseLayoutBuilder.build(
                        detail.contentType,
                        detail.releases,
                        artwork,
                        detail.seasonArtwork,
                        region = userRegion,
                        episodeGuide = detail.episodeGuide,
                    )
                    rawDetail = detail
                    _uiState.update {
                        it.copy(
                            post = detail,
                            isLoading = false,
                            // The real detail is on screen now; the
                            // optimistic header has done its job.
                            optimisticDetail = null,
                            // REA #2: the Match % for this title from the
                            // "For you" row on screen, or null when no row
                            // scored it.
                            matchPercent = MatchScoreStore.get(detail.id),
                            // P1-9 (Nov 2026): the similar rail is pending
                            // from the moment the detail paints — the
                            // fetch starts below, after the pre-resolve
                            // and the live fill, so without this the page
                            // would end at Cast with no placeholder
                            // until the fetch raised the flag. The old
                            // titles are cleared with it: a reload never
                            // shows the previous title's rail.
                            similarTitles = emptyList(),
                            similarLoading = true,
                            similarLoadCause = null,
                        )
                    }
                    // P2 cast (Nov 2026): the cast row's photos, resolved
                    // once per detail load (see loadCastPhotos).
                    loadCastPhotos(parseCastNames(detail.castNames))
                    // The catalog answer is ungated; what the viewer may SEE is decided here,
                    // from the entitlement the repository already holds.
                    publishViewerContent()
                    // E2 slice 2: the bell follows the handle, not the post id — a
                    // v2 detail whose bridge found no v1 post still has a handle
                    // worth following, so this is gated on the handle alone.
                    observeFollowed(detail.workRef)
                    // REA #2: the thumbs follow the same handle, for the same reason.
                    observeTitleFeedback(detail.workRef)
                    // Gap A2: pre-resolve the top link now, while the viewer
                    // is still reading the page, so Play does not pay the
                    // `playV2` round trip first.
                    // MM top-10 #6: the remembered server — the print that
                    // actually played last visit, read once per load. A
                    // failed read is "rank fresh", never an error, and a
                    // blank ref means this detail has no handle to remember
                    // by. The read sits before the pre-resolve so the warm
                    // itself prefers the remembered print.
                    rememberedPrint = runCatching {
                        detail.workRef?.takeIf { it.isNotBlank() }?.let { ref ->
                            preferredPrintStore?.rememberedPrintFor(ref)
                        }
                    }.getOrNull()
                    preresolveTopLink()
                    // S-11 (8 Dec 2026): warm the player now, while the
                    // viewer is still reading the page — the service bind
                    // and ExoPlayer build happen here, not after the Play
                    // tap — and pre-resolve every other ladder rung, so a
                    // rung tap reuses its bundle instead of paying a
                    // fresh `playV2` plus buffering.
                    prewarmPlayer()
                    preresolveOtherRungs()
                    // Verified-only downloads (Dec 2026): pre-verify the
                    // download link in the background on the same load, so
                    // the Download button is gated on a verdict, never on
                    // the ladder's guess — the viewer never taps Download
                    // and then hears "could not verify".
                    prepareDownloadForDetail()
                    // Live fill (detail open): the detail is on screen; if
                    // it still shows blanks, ask the server to fill just
                    // this title in the background and patch the fields in
                    // place when it answers. Never blocks the screen, never
                    // fires twice for one load — the staleness guard in
                    // maybeLiveFill drops an answer for a detail the viewer
                    // already left. After the Kids Lock gate above, so a
                    // blocked title never asks for a fill.
                    maybeLiveFill(detail)
                    // A row saved before this app had a handle becomes syncable the moment the
                    // catalog finally names its work. Nothing here fabricates a handle: an absent
                    // key is a no-op, and a present one is the server's own. On the v2 path the
                    // bridge's post id is the only id these calls may use — a 0 must never
                    // reach Room or the sync account.
                    if (detail.id > 0) {
                        if (workId >= 0) {
                            resolvedPostId = detail.id
                            observeFavorite()
                        }
                        syncAccountRepository.adoptWorkRef(detail.id, detail.workRef)
                        loadSimilarTitles(detail.id, detail)
                    } else if (postId > 0) {
                        loadSimilarTitles(postId, detail)
                    } else {
                        // P1-9: no id to ask the catalog about — the rail
                        // will never answer, so its skeleton must not
                        // stand forever.
                        _uiState.update { it.copy(similarLoading = false) }
                    }
                } else {
                    // F9 (Batch B): the server answered "no such title" — the
                    // list row still names it, when this process has it.
                    _uiState.update {
                        it.copy(
                            isLoading = false,
                            error = "This title is not available on the connected server.",
                            fallbackPost = catalogRepository.cachedPost(postId, workId),
                        )
                    }
                }
            } catch (ex: CancellationException) {
                // A cancelled load is not a failed load: rethrow so the
                // coroutine ends cancelled instead of painting an error
                // over a screen the viewer already left.
                throw ex
            } catch (ex: Exception) {
                // F9 (Batch B): the call failed — the list row still names
                // the title, when this process has it.
                _uiState.update {
                    it.copy(
                        isLoading = false,
                        error = friendlyNetworkError(
                            ex,
                            "We couldn't load this title right now. Please check your connection and try again.",
                        ),
                        fallbackPost = catalogRepository.cachedPost(postId, workId),
                    )
                }
            }
        }
    }

    private var similarJob: Job? = null

    private fun loadSimilarTitles(seedPostId: Int, current: PostDetail) {
        if (seedPostId <= 0) return
        similarJob?.cancel()
        similarJob = viewModelScope.launch {
            _uiState.update { it.copy(similarLoading = true, similarLoadCause = null) }
            // Diagnostics overhaul (2026-11-29): a failed rail used to
            // swallow its exception into an empty list, so the page
            // silently showed no rail — the exact silent-empty the
            // retest caught on /api/v1/related. The cause is kept now:
            // a genuinely empty page still shows no rail, but a failed
            // one says why and offers a retry.
            var loadCause: String? = null
            val items = try {
                // Frame-audit S1 (29 Nov 2026): the rail times out after
                // 8 s — the skeleton used to hang on OkHttp's 15 s read
                // timeout, and a hung rail reads as a broken page. A
                // timeout lands on the error + Retry path, never a
                // forever-skeleton. (TimeoutCancellationException must be
                // caught before CancellationException: it IS one.)
                val resp = withTimeout(12_000) { // Revyl 3424: above server 10s deadline
                    catalogRepository.getRelated(workId = seedPostId, page = 1, limit = 18)
                }
                // MX #7 — Kids Lock: similar titles pass the same rule —
                // a related row is still a row on the screen.
                val filtered = filterSimilarTitles(resp.results, current)
                if (_uiState.value.kidsMode) filtered.filter { KidsLock.isKidAppropriate(it) } else filtered
            } catch (ex: TimeoutCancellationException) {
                loadCause = "Similar titles took too long — try again"
                emptyList()
            } catch (ex: CancellationException) {
                throw ex
            } catch (ex: Exception) {
                loadCause = apiFailureCause(ex, null, 0L)
                    ?: "couldn't load similar titles"
                emptyList()
            }
            _uiState.update {
                it.copy(
                    similarTitles = items,
                    similarLoading = false,
                    similarLoadCause = loadCause,
                )
            }
            // Chunk 2 (2026-11-29, D-GAP-1 + D-GAP-4): the rail failure
            // is recorded per post with its cause — a failed rail used
            // to be UI-only, so a post whose rail never loads was
            // invisible in diagnostics. The cause lives in diagnostics
            // only now (DT-4, Dec 2026): the screen shows plain words,
            // never the raw cause. Only on a transition (see
            // [postHealthRecordKey]): a retry that fails the same way
            // is the same failure, not a new one. A successful load
            // clears the key, so a LATER failure with the same cause
            // records again. The post itself is fine — its supporting
            // load is what failed — so this is a rail failure, not a
            // dead end.
            if (loadCause == null) lastRecordedRailKey = null
            postHealthRecordKey(seedPostId, loadCause, lastRecordedRailKey)?.let { key ->
                lastRecordedRailKey = key
                DiagnosticsBus.recordPostHealth(
                    postId = seedPostId.toString(),
                    title = current.title,
                    outcome = PostHealthOutcome.RAIL_FAILED,
                    cause = loadCause,
                )
            }
            // App-speed (Nov 2026): warm the first similar titles'
            // details into the repository's memory cache, so tapping one
            // opens instantly. Gated on the same metered rule as poster
            // prefetch — no prefetch on a metered connection the viewer
            // never granted. Fire-and-forget on its own job: a slow or
            // failed prefetch must never hold the screen or the list, and
            // prefetchDetailFor never throws, so this cannot fail the load.
            if (items.isNotEmpty()) {
                viewModelScope.launch {
                    runCatching {
                        val allowed = settingsRepository.mobileDataAllowed.first()
                        if (!ImageSizingPolicy.shouldLoad(allowed, connectivityProbe.isMetered())) return@launch
                        val audio = detailWarmAudio(userRegion)
                        items.take(SIMILAR_DETAIL_PREFETCH_MAX).forEach { post ->
                            catalogRepository.prefetchDetailFor(post, audio)
                        }
                    }
                }
            }
        }
    }

    /**
     * Diagnostics overhaul (2026-11-29): re-ask the similar rail after
     * its load failed — the rail's own retry, not a whole-page reload.
     * A no-op when no detail is on screen: there is nothing to ask
     * about, and a reload would have no seed id.
     */
    fun retrySimilarTitles() {
        val current = _uiState.value.post ?: return
        val seed = current.id.takeIf { it > 0 } ?: postId.takeIf { it > 0 } ?: return
        loadSimilarTitles(seed, current)
    }

    fun toggleFavorite() {
        val currentPost = _uiState.value.post ?: return
        // Phase 7 (M1): a v2 detail whose work_ref bridge found no v1 post
        // carries id 0 — toggling it would write a junk Room row under 0.
        // The title is still viewable; only saving is refused, honestly.
        if (currentPost.id <= 0) {
            _uiState.update { it.copy(actionMessage = "Could not save this title right now.") }
            return
        }
        viewModelScope.launch {
            val isNowFav = favoritesRepository.toggleFavorite(currentPost)
            _uiState.update {
                it.copy(
                    isFavorite = isNowFav,
                    actionMessage = if (isNowFav) "Added to My List" else "Removed from My List",
                )
            }
        }
    }

    /**
     * Phase 7 (D1): "Start over" — forget where viewing stopped for the scope
     * the Resume button would play. The server row goes first (the
     * `removeProgress` endpoint the app defined but never called), then the
     * local rows; the resume state clears either way, so a refused server
     * delete can only bring the row back on the next sync, never by keeping
     * a button the viewer just removed.
     */
    fun removeProgress() {
        val detail = _uiState.value.post ?: return
        val ref = detail.workRef?.takeIf { it.isNotBlank() } ?: return
        val resume = _uiState.value.resume
        val season = resume?.season ?: 0
        val episode = resume?.episode ?: 0
        viewModelScope.launch {
            runCatching { syncAccountRepository.removeProgress(workRef = ref, season = season, episode = episode) }
            runCatching { watchHistoryDao.remove(ref, season, episode) }
            runCatching { syncedProgressDao.remove(ref, season, episode) }
            _uiState.update {
                it.copy(
                    resume = null,
                    resumePlayable = false,
                    actionMessage = "Removed from Continue Watching",
                )
            }
        }
    }

    fun clearActionMessage() {
        // 2-button detail (Nov 2026): the snackbar going away also ends
        // the "Starting…" guard and drops its action — a new Play tap
        // after a failure must work, and a stale action must not linger.
        _uiState.update {
            it.copy(
                actionMessage = null,
                playStarting = false,
                playProgress = null,
                playStage = null,
                snackbarActionLabel = null,
                snackbarAction = null,
            )
        }
    }

    /** A rung this app cannot present is downloaded, and the row says so — no hidden failure. */
    fun keepRung(option: QualityOption) {
        // MX #7 — Kids Lock: downloads are a locked surface — a kid taps
        // nothing that starts a file landing on the device.
        if (_uiState.value.kidsMode) {
            _uiState.update { it.copy(actionMessage = "Downloads are locked in Kids Mode.") }
            return
        }
        if (isLocked(option)) {
            _uiState.update { it.copy(actionMessage = VipQualityGate.lockedMessage(freeQualityCap)) }
            return
        }
        if (option.isProviderPage) {
            _uiState.update { it.copy(actionMessage = PAGE_NOT_A_FILE) }
            return
        }
        _uiState.update { it.copy(selectedBand = option.band) }
        keep(
            handle = option.streamId,
            printLabel = option.title,
            // 1-21: the rung's runner-ups, so a playlist winner can be
            // substituted with the first runner-up that resolves to a file.
            backupHandles = option.backupHandles,
            // Verified-only downloads (Dec 2026): the prepare answer's
            // own filename rides along, so the file lands under the name
            // the server verified instead of a rebuilt one.
            fileName = option.fileName,
            // 7 Dec 2026 (flaky failed-load retry, Defect C): the picked
            // band — a same-quality failover substitution is acceptable
            // against it.
            band = option.band,
            // Reuse-proven-play-link (Dec 2026): the rung's known facts
            // from prepare, so a tap on the rung the viewer is already
            // streaming skips both metadata asks.
            playingFacts = PlayingRungFacts(
                sizeBytes = option.sizeBytes,
                decrypt = option.decrypt,
            ),
            // HLS-to-file (9 Dec 2026): a direct tap on an HLS-only rung is offered the
            // choice — keep in app, or save as a file — instead of silently starting
            // the keep. Batch, season and retry taps never offer it.
            offerHlsFileChoice = true,
        )
    }

    /**
     * The tier a rung requires: VIP when the operator's gate reserves its band,
     * Standard otherwise. A property of the stream and the operator's policy,
     * never of the viewer — a VIP viewer reads "VIP" on the 1080p row they can
     * play, and a free viewer never sees that row at all (the gate removed it
     * and the hero's included pill says where it went). With the gate off, every rung is
     * Standard because nothing requires VIP.
     */
    fun tierLabelFor(option: QualityOption): String =
        if (qualityGateEnabled &&
            (VipQualityGate.isPremiumBand(option.band, freeQualityCap) ||
                VipQualityGate.isPremiumLabel(option.title, freeQualityCap))
        ) "VIP" else "Standard"

    /** A premium rung the current viewer may not take, decided from the same gate the UI uses. */
    internal fun isLocked(option: QualityOption): Boolean =
        !VipQualityGate.allowsBand(option.band, premiumAccess, freeQualityCap) ||
            (!premiumAccess && VipQualityGate.isPremiumLabel(option.title, freeQualityCap))

    /**
     * Keep one rung for offline playback, by OUR opaque handle.
     *
     * Which system owns the copy depends on what it is: a single file goes to the
     * device download (a public file in Movies/RaddStream); a segmented playlist
     * goes to the keep engine, which fetches the segments and plays them back
     * offline in-app. A page is neither and is refused before either is asked.
     *
     * 3 Dec 2026 (inventory 1-21): when the primary descriptor is a playlist
     * but the rung has runner-ups ([backupHandles]), the first runner-up that
     * resolves to a real file is substituted — the download then lands in
     * MediaStore as a device file instead of app-private HLS segments the
     * Local library never sees and the player cannot open. When no runner-up
     * names a file, the keep engine is the unchanged fallback (genuine
     * HLS-only). The substitution decision is the pure [chooseKeepDownload];
     * this function only resolves the handles for it.
     *
     * Every branch answers out loud: an accepted download routes to the Downloads
     * screen where its row is already moving; a legacy device learns it must grant
     * storage first, because a button that quietly does nothing is worse than one
     * that says no. The address handed to either system is our own redirector —
     * the server verified the handle, and the upstream location never enters this app.
     */
    private fun keep(
        handle: String,
        printLabel: String,
        backupHandles: List<String> = emptyList(),
        // Verified-only downloads (Dec 2026): the prepare answer's own
        // filename for this copy — verbatim, never rebuilt. Null for a
        // keep that did not come from a prepare answer.
        fileName: String? = null,
        // 7 Dec 2026 (flaky failed-load retry, Defect C): the picked
        // band ("720p") — a same-quality failover substitution is only
        // acceptable against it. Null when the caller never named one
        // (season/series keeps, the last-download retry): the strict
        // 1-2 rule stands there.
        band: String? = null,
        // Reuse-proven-play-link (Dec 2026): the rung's known facts
        // from prepare (size + decrypt). Only a caller that knows them
        // may take the playing-handle fast path below; every other
        // caller passes null and pays the metadata ask as before.
        playingFacts: PlayingRungFacts? = null,
        // HLS-to-file (9 Dec 2026): offer the viewer the choice between the engine
        // keep and "Save as file" when this tap resolves to a genuine playlist. Only
        // a direct download tap offers it — batch, season and retry taps start the
        // keep as before, never a dialog per episode.
        offerHlsFileChoice: Boolean = false,
    ) {
        lastDownload = handle to printLabel
        if (!downloadsEnabled) {
            lastDownload = null
            _uiState.update { it.copy(actionMessage = "Keeping files for offline is switched off for this server.") }
            return
        }
        if (handle.isBlank()) {
            _uiState.update { it.copy(actionMessage = "Nothing to download on this rung yet.") }
            return
        }
        // Session 123: the Wi-Fi-only gate, at the tap — the same gate
        // `keepPrint` already honours. The dialog must not offer a download
        // the switch forbids, and the viewer must hear why now, not after
        // confirming a size for a file that will never start.
        // Data Saver mode (Dec 2026): Wi-Fi preference — this gate no
        // longer refuses here. The target (HLS engine vs device file) is
        // only known after the metadata ask below, and the two targets
        // differ: a device-file keep proceeds and the download service
        // defers it to Wi-Fi, while an HLS keep still refuses. So the
        // gate lives in startKeep, target-aware, and this tap proceeds
        // to the ask.
        val workTitle = downloadWorkTitle(_uiState.value.post)
        viewModelScope.launch {
            // One metadata ask decides which download system owns this copy. A failed
            // ask falls through to the device path, which refuses with the same words it
            // always used — no new failure shape for a server that cannot answer.
            // 2-button detail (Nov 2026): the sheet row IS the confirmation —
            // there is no second dialog, so the download starts here.
            // 1-21: a failed ask is never silent — the viewer hears it now, even if
            // the device-file path's own refusal is lost on the way.
            // Reuse-proven-play-link (Dec 2026): the viewer is already
            // streaming this rung — the player IS the proof. Zero
            // metadata asks: the choice rides the player's own
            // descriptor into startKeep, and the server still verifies
            // at download-press time, so verified-only holds. A null
            // choice falls through to the resolve below, as before.
            val playingPlayback = PlayerSessionStore.Instance.activeRendition()?.playback
            val playingChoice = playingKeepChoice(
                handle,
                playingPlayback,
                playingFacts,
                backupHandles,
            )
            if (playingChoice != null) {
                startKeepOrOfferChoice(
                    PendingKeep(
                        handle = playingChoice.handle,
                        printLabel = printLabel,
                        title = workTitle,
                        sizeBytes = playingChoice.sizeBytes,
                        resumable = playingChoice.resumable,
                        target = playingChoice.target,
                        posterUrl = _uiState.value.post?.posterUrl,
                        backupHandles = playingChoice.remainingBackups,
                        fileName = fileName,
                        band = band,
                        meta = playingChoice.meta,
                        // HLS-to-file (9 Dec 2026): the playing rung's own per-stream
                        // headers ride into the file download — the fix #1 seam, fed
                        // from PlaybackInfo.httpHeaders, the same source #1 wires.
                        httpHeaders = playingPlayback?.httpHeaders ?: emptyMap(),
                    ),
                    offerHlsFileChoice,
                )
                return@launch
            }
            val choice = resolveKeepChoice(handle, backupHandles, band = band)
            if (choice.primaryResolveFailed) {
                _uiState.update { it.copy(actionMessage = "Couldn't reach the server just now — try again.") }
            }
            if (choice.handle != handle) {
                // A file runner-up was substituted for the playlist primary:
                // the retry and the banner track the handle that actually lands.
                lastDownload = choice.handle to printLabel
            }
            startKeepOrOfferChoice(
                PendingKeep(
                    handle = choice.handle,
                    printLabel = printLabel,
                    title = workTitle,
                    sizeBytes = choice.sizeBytes,
                    resumable = choice.resumable,
                    target = choice.target,
                    // D10: the detail post's own poster rides along, so the
                    // device-file row paints real art.
                    posterUrl = _uiState.value.post?.posterUrl,
                    backupHandles = choice.remainingBackups,
                    // Verified-only downloads (Dec 2026): the name belongs
                    // to the handle prepare verified. A substituted file
                    // (a playlist primary swapped for a file runner-up)
                    // is a different file, so it must not wear the
                    // primary's name — it falls back to the derived one.
                    fileName = if (choice.handle == handle) fileName else null,
                    band = band,
                    // Reuse-proven-play-link (Dec 2026): the descriptor
                    // the resolve above already fetched rides into the
                    // enqueue, so the tap costs one metadata ask total
                    // instead of two.
                    meta = choice.meta,
                ),
                offerHlsFileChoice,
            )
        }
    }

    /**
     * Resolve the download choice for one tap: the primary descriptor, plus
     * the runner-ups when the primary is a playlist. Backups resolve one at
     * a time and stop at the first file — a playlist primary never pays for
     * resolves it will not use. The decision itself is the pure
     * [chooseKeepDownload]; this function only fetches the descriptors.
     */
    private suspend fun resolveKeepChoice(
        handle: String,
        backupHandles: List<String>,
        /** The picked band ("720p"), or null when the caller never named one — null keeps the strict 1-2 rule. */
        band: String? = null,
    ): KeepDownloadChoice {
        val primaryMeta = runCatching { catalogRepository.resolveStream(handle) }.getOrNull()
        val primaryTarget = if (primaryMeta != null && primaryMeta.success) {
            keepTargetFor(primaryMeta.mimeType, primaryMeta.kind, primaryMeta.fileSizeBytes)
        } else {
            KeepTarget.DeviceFile
        }
        if (primaryTarget != KeepTarget.EngineHls) {
            // A resumable file primary stands: every runner-up rides along,
            // untried, for the device-file path's retry failover (the batch
            // path passed them to enqueue before 1-21, and still does).
            if (primaryMeta?.resumable == true || backupHandles.isEmpty()) {
                return chooseKeepDownload(handle, primaryMeta, backupHandles.map { it to null }, band = band)
            }
            // 7 Dec 2026 (build 2817): a non-resumable file primary does not
            // stand unchallenged — resolve the runner-ups (bounded, as the
            // playlist branch does) so a resumable one can win the download.
            // The first resumable runner-up wins; the runner-ups after it
            // ride along, then the non-resumable primary as the last resort.
            // Lane 3: the bound here is MAX_KEEP_RESUMABLE_RESOLVES (6),
            // not the playlist bound (3) — the first resumable 720p
            // runner-up for Toy Story 5 sits at backup index 5.
            val tried = mutableListOf<Pair<String, StreamResponse?>>()
            for ((index, backup) in backupHandles.take(MAX_KEEP_RESUMABLE_RESOLVES).withIndex()) {
                val meta = runCatching { catalogRepository.resolveStream(backup) }.getOrNull()
                tried += backup to meta
                val choice = chooseKeepDownload(handle, primaryMeta, tried, band = band)
                if (choice.target == KeepTarget.DeviceFile && choice.handle != handle) {
                    return choice.copy(remainingBackups = backupHandles.drop(index + 1) + handle)
                }
            }
            return chooseKeepDownload(handle, primaryMeta, backupHandles.map { it to null }, band = band)
        }
        if (backupHandles.isEmpty()) {
            return chooseKeepDownload(handle, primaryMeta, emptyList(), band = band)
        }
        val tried = mutableListOf<Pair<String, StreamResponse?>>()
        for ((index, backup) in backupHandles.take(MAX_KEEP_BACKUP_RESOLVES).withIndex()) {
            val meta = runCatching { catalogRepository.resolveStream(backup) }.getOrNull()
            tried += backup to meta
            val choice = chooseKeepDownload(handle, primaryMeta, tried, band = band)
            if (choice.target == KeepTarget.DeviceFile) {
                // The runner-ups after the winner ride along too — tried
                // or not — for the device-file path's retry failover.
                return choice.copy(remainingBackups = backupHandles.drop(index + 1))
            }
        }
        return chooseKeepDownload(handle, primaryMeta, tried, band = band)
    }

    /**
     * HLS-to-file (9 Dec 2026): start the keep — or offer the viewer the choice first.
     * A genuine playlist tap (EngineHls) from a direct download tap stops at the choice
     * sheet: "Keep in app" starts the engine keep as before, "Save as file" re-targets
     * the same keep at the HLS-file path. Anything else starts at once: a file keep has
     * nothing to choose, and a batch/season/retry tap never offers a dialog.
     */
    private fun startKeepOrOfferChoice(pending: PendingKeep, offerHlsFileChoice: Boolean) {
        if (offerHlsFileChoice && hlsFileChoiceOffered(pending.target)) {
            _uiState.update { it.copy(hlsDownloadChoice = pending) }
            return
        }
        startKeep(pending)
    }

    /** The viewer's "Save as file" pick: the same keep, re-targeted at the HLS-file path. */
    fun chooseHlsSaveAsFile() {
        val pending = _uiState.value.hlsDownloadChoice ?: return
        _uiState.update { it.copy(hlsDownloadChoice = null) }
        startKeep(pending.copy(target = KeepTarget.HlsFile))
    }

    /** The viewer's "Keep in app" pick: the engine keep, exactly as the tap would have done. */
    fun chooseHlsKeepInApp() {
        val pending = _uiState.value.hlsDownloadChoice ?: return
        _uiState.update { it.copy(hlsDownloadChoice = null) }
        startKeep(pending)
    }

    /** The choice sheet dismissed without choosing: nothing started. */
    fun dismissHlsDownloadChoice() {
        _uiState.update { it.copy(hlsDownloadChoice = null) }
    }

    /**
     * 2-button detail (Nov 2026): start the download a sheet row chose.
     * The device-file path checks free space first (the engine path
     * already checks its own storage): the size plus a 500 MB floor must
     * fit, or the viewer hears the real numbers and gets a "Free space"
     * button to the Downloads screen instead of a download that dies
     * halfway. Nothing auto-navigates away from detail — the snackbar
     * offers "See downloads" instead.
     */
    private fun startKeep(pending: PendingKeep) {
        // Session 123: the gate again, at start time — the Wi-Fi state can
        // change while the metadata ask is in flight, and the start is the
        // moment the bytes would actually begin.
        // Data Saver mode (Dec 2026): Wi-Fi preference — the gate is now
        // target-aware. An HLS keep (engine) still refuses on mobile data
        // (the engine has no deferral — it would fetch the bytes now). A
        // device-file keep proceeds: the download service defers it to
        // Wi-Fi, so the viewer hears "will download on Wi-Fi" and the
        // row waits in Downloads instead of refusing.
        if (DataSaver.wifiOnlyBlocks(wifiOnlyDownloads, onWifi)) {
            if (pending.target == KeepTarget.EngineHls) {
                _uiState.update {
                    it.copy(actionMessage = "Wi-Fi only is on — connect to Wi-Fi to download this title. You can change it in Settings.")
                }
                return
            }
            _uiState.update {
                it.copy(actionMessage = "Will download when you're on Wi-Fi. Tap it in Downloads to download now.")
            }
        }
        viewModelScope.launch {
            if (pending.target == KeepTarget.EngineHls) {
                keepViaEngine(pending.handle, pending.printLabel, pending.title, pending.sizeBytes, pending.resumable)
                return@launch
            }
            // HLS-to-file (9 Dec 2026): a playlist names no size — the ~1 KB manifest size
            // would misname the "needs" figure — so the floor-only check runs (null size),
            // the same rule the repository's own enqueue applies.
            when (val room = deviceFileRoom(if (pending.target == KeepTarget.HlsFile) null else pending.sizeBytes)) {
                is FreeSpaceVerdict.NotEnough -> {
                    lastDownload = null
                    _uiState.update {
                        it.copy(
                            actionMessage = notEnoughSpaceMessage(room.neededBytes, room.freeBytes),
                            snackbarActionLabel = "Free space",
                            snackbarAction = SnackbarAction.SEE_DOWNLOADS,
                        )
                    }
                    return@launch
                }
                is FreeSpaceVerdict.Ok -> Unit
            }
            // Smart downloader (8 Dec 2026): say honestly what this download
            // will reuse — the service adopts the bytes itself, this query
            // is only for the message. A mismatch is not a refusal: the
            // download still runs, from zero, and the viewer hears why.
            // A failed ask says nothing (the download proceeds as before).
            val reuseDecision = runCatching {
                adoption.decide(pending.handle, pending.printLabel)
            }.getOrNull()
            // D10: the pending keep carries the detail post's poster, so
            // the device-file row paints real art. The runner-ups ride
            // along too (1-21): a retry after a transport stall fails over
            // to the next copy for this quality instead of re-trying the
            // same stalled one.
            // HLS-to-file (9 Dec 2026): the same keep, on the HLS-file path — a real
            // public file instead of an engine keep. The outcome handling below is
            // shared: the banner, the reuse message, the permission and refusal
            // answers are the same for both device-file paths.
            val outcome = if (pending.target == KeepTarget.HlsFile) {
                deviceDownloads.enqueueHlsFile(
                    pending.handle,
                    pending.title,
                    pending.printLabel,
                    pending.posterUrl,
                    // Verified-only downloads (Dec 2026): the prepare
                    // answer's own filename, verbatim.
                    fileName = pending.fileName,
                    // 7 Dec 2026 (flaky failed-load retry, Defect C): the
                    // picked band — a same-quality failover substitution is
                    // acceptable against it.
                    band = pending.band,
                    // HLS-to-file (9 Dec 2026): the playing rung's own per-stream
                    // headers — the fix #1 seam, fed from PlaybackInfo.httpHeaders.
                    headers = pending.httpHeaders,
                    // Reuse-proven-play-link (Dec 2026): the descriptor the
                    // keep already fetched (or the player's own, for the
                    // handle it streams now) — the enqueue reuses it instead
                    // of asking again.
                    resolvedMeta = pending.meta,
                )
            } else {
                deviceDownloads.enqueue(
                    pending.handle,
                    pending.title,
                    pending.printLabel,
                    pending.posterUrl,
                    pending.backupHandles,
                    // Verified-only downloads (Dec 2026): the prepare
                    // answer's own filename, verbatim.
                    fileName = pending.fileName,
                    // 7 Dec 2026 (flaky failed-load retry, Defect C): the
                    // picked band — a same-quality failover substitution is
                    // acceptable against it.
                    band = pending.band,
                    // Reuse-proven-play-link (Dec 2026): the descriptor the
                    // keep already fetched (or the player's own, for the
                    // handle it streams now) — the enqueue reuses it instead
                    // of asking again.
                    resolvedMeta = pending.meta,
                )
            }
            when (outcome) {
                is DeviceDownloadResult.Enqueued -> {
                    lastDownload = null
                    when (val decision = reuseDecision) {
                        is ReuseDecision.Reuse -> {
                            val total = decision.totalBytes
                            if (total > 0) {
                                val percent = ((decision.prefixBytes * 100) / total).toInt().coerceIn(0, 100)
                                _uiState.update {
                                    it.copy(
                                        actionMessage = "$percent% already saved on this phone — " +
                                            "the download will only fetch the remaining ${100 - percent}%.",
                                    )
                                }
                            }
                        }
                        is ReuseDecision.QualityMismatch -> {
                            _uiState.update {
                                it.copy(
                                    actionMessage = "You watched this in ${decision.watchedPrintLabel} — " +
                                        "downloading in ${pending.printLabel} fetches the full file.",
                                )
                            }
                        }
                        else -> Unit
                    }
                    // Frame-audit D1: the live banner owns the progress
                    // now — no static snackbar, no stale size.
                    armDownloadBanner(pending.handle, pending.printLabel)
                }
                is DeviceDownloadResult.NeedsPermission ->
                    _navEvents.emit(DetailNavigationEvent.DownloadNeedsPermission)
                is DeviceDownloadResult.Refused -> {
                    lastDownload = null
                    _uiState.update { it.copy(actionMessage = outcome.message) }
                }
            }
        }
    }

    /**
     * Season quality switch (Dec 2026): open the Download sheet for
     * one season — as a batch, so the viewer picks ONE quality for
     * the whole season (not the highest copy per episode, as the old
     * plan did). The sheet offers only the bands every episode has
     * a copy in, pre-selected on the Data Saver-aware default (see
     * [openBatchDownloadSheet]); each episode then downloads at that
     * band, with per-episode progress in Downloads. Packed episodes
     * are skipped here: their file is the season pack, kept from its
     * own banner, and downloading it once per episode would fetch
     * the same file many times.
     */
    fun openDownloadSeasonSheet(season: SeasonGroup) {
        // MX #7 — Kids Lock: downloads are a locked surface.
        if (_uiState.value.kidsMode) {
            _uiState.update { it.copy(actionMessage = "Downloads are locked in Kids Mode.") }
            return
        }
        val targets = season.episodes
            .filter { !it.onlyPacked }
            .filter { episode ->
                ladderForEpisode(season.number, episode.numberWithinSeason).options.any {
                    !it.isProviderPage && it.streamId.isNotBlank()
                }
            }
            .map { BatchEpisodeTarget(season.number, it.numberWithinSeason) }
        if (targets.isEmpty()) {
            _uiState.update { it.copy(actionMessage = "Nothing to download in this season yet.") }
            return
        }
        openBatchDownloadSheet(targets)
    }

    /**
     * Keep one HLS title through the in-app keep engine: it fetches the playlist's
     * segments from our redirector and plays them back offline. Adopt pins the row,
     * so the sweeper never ages out a file the Downloads list calls kept.
     *
     * 2-button detail (Nov 2026): returns true when a download actually
     * started (the old caller counted a failed engine keep as started).
     * [quiet] is for the season/batch loops, which report one total at
     * the end instead of one message per episode. The engine path
     * already checks its own storage; the device-file path's free-space
     * check lives in [startKeep] / [startBatchDownload].
     */
    private suspend fun keepViaEngine(
        handle: String,
        printLabel: String,
        title: String,
        sizeBytes: Long?,
        resumable: Boolean,
        quiet: Boolean = false,
    ): Boolean {
        val engine = CacheEngineHolder.engine
        if (engine == null) {
            lastDownload = null
            if (!quiet) _uiState.update { it.copy(actionMessage = "Download engine not wired into this build yet") }
            return false
        }
        val baseUrl = runCatching { apiProvider.currentBaseUrl() }.getOrNull()
        if (baseUrl == null) {
            lastDownload = null
            if (!quiet) _uiState.update { it.copy(actionMessage = "Connect to a catalog server before downloading.") }
            return false
        }
        val url = withVipPass(
            streamRedirectUrl(baseUrl, handle),
            // Session 123: the keep fetches bytes through the same redirector
            // the player uses, so the same pass rides it — a VIP keep of a
            // premium print downloads instead of 402ing.
            syncAccountRepository.currentVipPass(),
        )
        val request = AdoptRequest(
            key = CacheSessionKey(renditionKey = handle, url = url),
            url = url,
            fetchedBytesSoFar = 0L,
            isByteCursorKnown = false,
            positionMs = 0L,
            bufferedMs = 0L,
            durationMs = 0L,
            // 3 Dec 2026 (inventory 1-20): never carry a playlist-sized
            // file_size as the keep's total — it is the manifest's size (the
            // Doraemon 720p playlist was 1,157 bytes), and the row would read
            // "1 KB" on a 1.2 GB keep. Leave it unknown; the drive stamps the
            // real total at completion (see driveMedia3Hls).
            expectedTotalBytes = sizeBytes?.takeIf { it > 0 && !KeepIdentity.isPlaylistSized(it) },
            resumable = resumable,
            printLabel = printLabel,
            // Frame-audit D3 (29 Nov 2026): never store the quality label
            // as the title — a keep titled "Standard quality" is the D3/D5
            // bug. The display guard still covers older rows; this stops
            // new ones at the door.
            title = if (title.trim().equals(printLabel.trim(), ignoreCase = true)) "Untitled download" else title,
            sharesCacheStorage = false,
            // The post id rides into the task row so the Downloads
            // auto-delete sweep can match this keep by identity, never by
            // title string. The loaded post's id first, the detail's own
            // id as fallback; 0 means unknown, and an unknown keep is
            // never auto-deleted.
            postId = _uiState.value.post?.id?.takeIf { it > 0 }
                ?: resolvedPostId.takeIf { it > 0 } ?: 0,
        )
        val result = try {
            engine.adopt(request)
        } catch (t: Throwable) {
            KeepResult.Failed(t.message ?: "engine error")
        }
        when (result) {
            is KeepResult.Stored, is KeepResult.OnlyPlayableInApp -> {
                lastDownload = null
                if (!quiet) {
                    // Frame-audit D1: the size is the plausible one only — a
                    // 513-byte resolve answer never renders as a size.
                    val size = QualityOption.plausibleSizeLine(sizeBytes)?.let { " · $it" } ?: ""
                    _uiState.update {
                        it.copy(
                            actionMessage = "Downloading $printLabel$size",
                            snackbarActionLabel = "See downloads",
                            snackbarAction = SnackbarAction.SEE_DOWNLOADS,
                        )
                    }
                }
                return true
            }
            is KeepResult.StorageFull -> {
                lastDownload = null
                if (!quiet) {
                    _uiState.update {
                        it.copy(
                            actionMessage = "Not enough space to keep this title — needs " +
                                CacheAffordance.formatBytes(result.requiredBytes) + ", " +
                                CacheAffordance.formatBytes(result.availableBytes) + " free.",
                            snackbarActionLabel = "Free space",
                            snackbarAction = SnackbarAction.SEE_DOWNLOADS,
                        )
                    }
                }
                return false
            }
            is KeepResult.Failed -> {
                lastDownload = null
                if (!quiet) _uiState.update { it.copy(actionMessage = result.message) }
                return false
            }
            is KeepResult.Interrupted -> {
                lastDownload = null
                if (!quiet) _uiState.update { it.copy(actionMessage = "Download paused — it will resume on its own.") }
                return false
            }
            KeepResult.EngineNotWired -> {
                lastDownload = null
                if (!quiet) _uiState.update { it.copy(actionMessage = "Download engine not wired into this build yet") }
                return false
            }
        }
    }

    /** Re-run the request that stopped for a storage grant, once the viewer allows it. */
    fun retryLastDownload() {
        lastDownload?.let { (handle, label) -> keep(handle, label) }
    }

    private var lastDownload: Pair<String, String>? = null

    /**
     * Gap A2 — the pre-resolved top link: the `playV2` bundle for the best
     * print, resolved when the detail opened, so Play reuses it instead of
     * calling the server again. A failed pre-resolve leaves all three null
     * and Play falls back to its own call — a warm-up that fails is silent,
     * never an error the viewer sees.
     */
    private var preresolvedReleaseId: Int? = null
    private var preresolvedResult: V2PlayResult? = null
    private var preresolvedAtMs: Long? = null
    private var preresolveJob: Job? = null
    /**
     * S-11 (8 Dec 2026) — the pre-resolved bundles for the OTHER rungs: one
     * `playV2` result per print release id, same freshness rule as the top
     * link ([isPreresolveFresh]). The top link keeps its own three fields
     * above — its path is untouched — and [freshPreresolved] reads the top
     * slot first, then this map, so a Play reuses whichever bundle is fresh
     * for the print it presses. Cleared with the top slot on every reload,
     * so a new title never serves the old title's bundles.
     */
    private data class PreresolvedRung(val result: V2PlayResult, val atMs: Long)
    private val preresolvedRungs = mutableMapOf<Int, PreresolvedRung>()
    private var preresolveRungsJob: Job? = null
    private var preresolveRefreshCount: Int = 0
    private val preresolvingReleaseIds = mutableSetOf<Int>()
    private val warmedRungHandles = mutableSetOf<String>()
    /**
     * MM top-10 #6: the remembered server for this title — the print that
     * actually played last visit, read once per detail load. Null means
     * "rank fresh". Read in [loadDetail] before the pre-resolve, used by
     * [preresolveTopLink] and [playBest], and refreshed by
     * [rememberPlayedPrint] whenever a Play actually launches.
     */
    private var rememberedPrint: RememberedPrint? = null

    /**
     * MM top-10 #6 — remember the print that actually launched, so the
     * next visit pre-resolves it first. Called on every path that starts
     * playback (bundle, local file, fallback link); a failed start never
     * records. Silent throughout: a store failure must never break
     * playback, and the in-memory [rememberedPrint] updates at once so a
     * second Play on this page already prefers the copy that just worked.
     */
    private fun rememberPlayedPrint(print: RankedPrint, link: RankedLink) {
        val remembered = RememberedPrint(
            releaseId = print.releaseId,
            streamId = link.streamId,
            band = print.resolution.wire,
        )
        rememberedPrint = remembered
        val ref = _uiState.value.post?.workRef?.takeIf { it.isNotBlank() } ?: return
        val store = preferredPrintStore ?: return
        viewModelScope.launch {
            runCatching { store.rememberPrint(ref, remembered) }
        }
    }
    /**
     * S-11 — the pre-warmed player: the MediaController this detail holds
     * so the PlaybackService (and its ExoPlayer) is built while the viewer
     * reads the page, not after they tap Play. The controller never plays
     * anything — it only holds the service binding — and it is released in
     * [onCleared]. No `startService`: the Detail destination stays on the
     * back stack under Player, so this binding alone keeps the warm
     * service alive across the navigation, and it dies with the last
     * controller exactly as it does today — no started service to leak.
     */
    private var prewarmController: MediaController? = null
    private var prewarmStarted: Boolean = false
    private var prewarmReleased: Boolean = false
    private var liveFillJob: Job? = null
    /** Verified-only downloads (Dec 2026): the in-flight prepare call, if any. */
    private var downloadPrepareJob: Job? = null
    /**
     * Verified-only downloads (Dec 2026): the release the current prepare
     * verdict covers, or null when no verdict is live. Resume landing
     * after load can advance the next episode, so the prepare that fired
     * at load may cover an episode the button no longer saves —
     * [maybeReprepareDownload] re-fires when this no longer names the
     * current target. Season-scope prepare: this names the TARGET print
     * (the next episode's), and the verdict may have been won by a
     * fallback episode instead — the re-prepare check is about whether
     * the target moved, not which episode verified, so a fallback
     * verdict never re-fires spuriously.
     */
    private var downloadPreparedReleaseId: Int? = null

    /**
     * Live fill (detail open): ask the server to fill just this title's
     * missing metadata, in the background, and patch the fields in place
     * when it answers. Fires once per load, only when the detail shows a
     * blank displayable field, and only after the Kids Lock gate — the
     * call site sits past it. A v2 row names its work id; a v1 row its
     * post id (a v2 detail whose bridge found no v1 post still has its
     * work id). The staleness guard drops an answer for a detail the
     * viewer already left: only the exact instance this load showed may
     * be patched, by reference. A failure is silent — the repository
     * answers null and the detail keeps the blanks it already shows.
     */
    private fun maybeLiveFill(detail: PostDetail) {
        if (!detail.hasMissingDisplayFields()) return
        // The v2 path names the work; the v1 path names the post. A v2
        // detail whose bridge found no v1 post still has its work id.
        // Exactly one id is sent — the server refuses a body with both.
        val work = workId.takeIf { it >= 0 }
        val post = if (work == null) {
            postId.takeIf { it > 0 } ?: detail.id.takeIf { it > 0 }
        } else {
            null
        }
        if (work == null && post == null) return
        liveFillJob?.cancel()
        liveFillJob = viewModelScope.launch {
            val filled = catalogRepository.enrichWorkDetail(workId = work, postId = post)
                ?: return@launch
            if (filled.isEmpty()) return@launch
            val current = _uiState.value.post ?: return@launch
            if (current !== detail) return@launch
            val patched = current.withLiveFill(filled)
            if (patched == current) return@launch
            rawDetail = patched
            _uiState.update { it.copy(post = patched) }
        }
    }

    /**
     * Pre-resolve better (2026-11-13) — the byte seed's linger gate and the
     * key of the seed this detail started. The gate waits out
     * [PREVIEW_SEED_LINGER_MS] after the bundle lands before the seed may
     * run, so a viewer who leaves at once never starts a download; the key
     * is what [onCleared] cancels in the engine when the viewer does leave
     * after the seed started — the download lives in the engine's scope,
     * not this ViewModel's, so cancelling the ViewModel's jobs alone would
     * never stop it.
     */
    private val previewSeedGate = PreviewSeedGate(viewModelScope)
    private var seededPreviewKey: CacheSessionKey? = null

    /**
     * Pre-resolve better (2026-11-13) — leaving the detail stops everything
     * this detail started: the in-flight pre-resolve, a seed still waiting
     * out its linger, and — through the engine — a seed already downloading
     * for a title the viewer abandoned. The engine cancels only an
     * opportunistic auto-preview row; a row the viewer promoted to a keep
     * is never touched. `viewModelScope` is cancelled on clear anyway; the
     * explicit cancels here are the record that the seed's engine side is
     * owned by this screen too.
     */
    override fun onCleared() {
        preresolveJob?.cancel()
        preresolveRungsJob?.cancel()
        downloadPrepareJob?.cancel()
        previewSeedGate.cancel()
        // S-11: the pre-warm controller is this screen's — release it, and
        // remember the release so a bind landing after the clear frees its
        // controller at once instead of holding the service for a dead
        // screen. The Player's own controller is unaffected: it binds the
        // same session separately.
        prewarmReleased = true
        prewarmController?.release()
        prewarmController = null
        seededPreviewKey?.let { key ->
            seededPreviewKey = null
            CacheEngineHolder.engine?.cancelPreview(key)
        }
        super.onCleared()
    }

    /**
     * S-11 — the one `playV2` call every pre-resolve path shares: the top
     * link, the other rungs, the next episode, the refresh. Same ceiling
     * ([PRERESOLVE_TIMEOUT_MS]), same quality preference, same universe as
     * the Play-press call — extracted, not changed — so the three paths
     * can never drift apart on what they ask the server for. Null (never a
     * throw) on any failure: a warm-up that fails is silent.
     */
    private suspend fun fetchPlayV2Bundle(print: RankedPrint): V2PlayResult? =
        runCatching {
            withTimeout(PRERESOLVE_TIMEOUT_MS) {
                catalogRepository.playV2(
                    print.releaseId,
                    prefer = DataSaver.playPrefer(dataSaver, onWifi),
                    // Salaar (2026-11-12): a v2 detail's best print is a
                    // cat id — warming the wrong title's bundle would
                    // cache it for Play to reuse, so the universe rides
                    // along here exactly as it does at Play-press time.
                    legacyReleaseId = workId < 0,
                )
            }
        }.getOrNull()

    /**
     * Gap A2: resolve the best print's `playV2` bundle while the viewer is
     * still on the detail page. Same ceiling ([PRERESOLVE_TIMEOUT_MS]) and
     * same quality preference as the Play-press call, same print Play would
     * pick, and a locked print is never warmed — warming a rung the viewer
     * may not play would spend the server's answer on nothing.
     *
     * On Wi-Fi the winner's first bytes are also pre-buffered through the
     * engine's preview seed (the same bounded, silent seed the player uses
     * for the next episode): the budget there decides whether the bytes are
     * affordable, and a preview that fails is silent — Play still works, it
     * just waits on the first bytes again. Mobile data never pre-buffers.
     */
    private fun preresolveTopLink() {
        preresolveJob?.cancel()
        previewSeedGate.cancel()
        preresolvedReleaseId = null
        preresolvedResult = null
        preresolvedAtMs = null
        // MM top-10 #6: the remembered server first — the print that
        // actually played last visit, when it is still in this layout
        // and can play now. Otherwise the best print the caller may
        // actually play, as before.
        val best = preferredPrintOf(_uiState.value.layout, rememberedPrint, premiumAccess, freeQualityCap)
            ?: bestPlayablePrintOf(_uiState.value.layout, premiumAccess, freeQualityCap) ?: return
        // Salaar (2026-11-13): the warm is chosen VIP-aware — the best print
        // the caller may actually play (Salaar: 720p for a free viewer, never
        // the 2160p print the server refuses to bundle). The step-down below
        // stays as defence in depth: the warm print is already free, so it
        // passes through unchanged.
        val warm = playStartPrint(_uiState.value.layout, best, premiumAccess, freeQualityCap) ?: return
        preresolveJob = viewModelScope.launch {
            val result = fetchPlayV2Bundle(warm) ?: return@launch
            if (result.bundle.renditions.isEmpty()) return@launch
            preresolvedReleaseId = warm.releaseId
            preresolvedResult = result
            preresolvedAtMs = System.currentTimeMillis()
            // Pre-resolve better (2026-11-13): the bundle itself is ready
            // immediately — Play reuses it at once. The byte seed is not
            // immediate any more: the gate waits out the linger and
            // re-checks this bundle is still current and the device is
            // still on Wi-Fi before a single byte moves.
            if (onWifi) {
                previewSeedGate.schedule(
                    stillWanted = {
                        shouldSeedAfterLinger(
                            preresolvedReleaseId,
                            preresolvedAtMs,
                            warm.releaseId,
                            onWifi,
                            System.currentTimeMillis(),
                        )
                    },
                    seed = { seedPreviewTopLink(warm, result) },
                )
            }
        }
    }

    /**
     * S-11 — bind the player while the viewer is still on the detail page.
     * Building a [MediaController] starts the [PlaybackService] and builds
     * its ExoPlayer in `onCreate`, so the Play tap no longer pays the cold
     * service-bind + player-build wait (~0.3–0.8 s). Same token and builder
     * [PlayerViewModel.connectController] uses; this controller never plays
     * anything, never attaches a listener, and never touches playback
     * state — it only holds the binding until [onCleared] releases it, so
     * the Player's own controller takes over a service that is already
     * warm. Once per ViewModel: a reload of the same title reuses the
     * binding it already holds. Silent on any failure — a warm-up that
     * fails leaves Play exactly as it was.
     */
    @OptIn(UnstableApi::class)
    private fun prewarmPlayer() {
        if (prewarmStarted || prewarmReleased) return
        prewarmStarted = true
        runCatching {
            val token = SessionToken(appContext, ComponentName(appContext, PlaybackService::class.java))
            val future = MediaController.Builder(appContext, token).buildAsync()
            future.addListener({
                try {
                    val controller = future.get()
                    if (prewarmReleased) {
                        controller.release()
                    } else {
                        prewarmController = controller
                    }
                } catch (t: Throwable) {
                    Log.e("DetailViewModel", "Player pre-warm bind failed", t)
                }
            }, ContextCompat.getMainExecutor(appContext))
        }
    }

    /**
     * S-11 — the fresh pre-resolved bundle for this print, top slot first
     * then the rung map: the one lookup [playPrint] makes, so a tap on any
     * pre-resolved print reuses its bundle. The freshness rule is the
     * top link's own ([isPreresolveFresh]) in both slots — a rung bundle
     * is never reused past its window, it just falls back to a fresh call.
     */
    private fun freshPreresolved(releaseId: Int, nowMs: Long = System.currentTimeMillis()): V2PlayResult? {
        preresolvedResult.takeIf {
            isPreresolveFresh(preresolvedReleaseId, preresolvedAtMs, releaseId, nowMs)
        }?.let { return it }
        return preresolvedRungs[releaseId]
            ?.takeIf { isPreresolveFresh(releaseId, it.atMs, releaseId, nowMs) }
            ?.result
    }

    /**
     * S-11 — pre-resolve every ladder rung besides the top one, plus the
     * next episode's ladder, and keep the 120 s window fresh while the
     * page is open. One sequential job, so the server never sees a burst:
     * each print's bundle lands in the map as it arrives, and a Play tap
     * mid-pass already reuses the rungs that landed. A reload cancels the
     * old pass and clears the map — a new title never serves the old
     * title's bundles. Silent throughout: any failure just leaves that
     * rung to resolve at Play time, exactly as today.
     */
    private fun preresolveOtherRungs() {
        preresolveRungsJob?.cancel()
        preresolvedRungs.clear()
        warmedRungHandles.clear()
        preresolveRefreshCount = 0
        preresolveRungsJob = viewModelScope.launch {
            preresolveRungPass()
            // The window refresh: re-run the pass while the page is open,
            // at most [PRERESOLVE_MAX_REFRESHES] times. A pass only
            // re-resolves a print whose bundle aged past the refresh
            // point — a fresh one is skipped, never re-asked.
            repeat(PRERESOLVE_MAX_REFRESHES) {
                delay(PRERESOLVE_REFRESH_AFTER_MS)
                if (!preresolveNeedsRefresh()) return@repeat
                preresolveRefreshCount++
                refreshTopPreresolve()
                preresolveRungPass()
            }
        }
    }

    /** S-11 — the refresh fires when any bundle this page holds aged out. */
    private fun preresolveNeedsRefresh(nowMs: Long = System.currentTimeMillis()): Boolean {
        if (shouldRefreshPreresolve(preresolvedAtMs, nowMs)) return true
        return preresolvedRungs.values.any { shouldRefreshPreresolve(it.atMs, nowMs) }
    }

    /**
     * S-11 — one rung pass: the other bands' prints, the next episode's
     * print when it is known, and the ladder handles the rung taps
     * themselves navigate on. Sequential and skipping anything already
     * fresh — a refresh pass re-asks only what aged out.
     */
    private suspend fun preresolveRungPass() {
        val layout = _uiState.value.layout ?: return
        val topId = preresolvedReleaseId
            ?: bestPlayablePrintOf(layout, premiumAccess, freeQualityCap)?.releaseId
        for (print in rungPrintsToPreresolve(layout, premiumAccess, freeQualityCap, excludeReleaseId = topId)) {
            preresolveRungPrint(print)
        }
        nextEpisodePrintToPreresolve(layout, _uiState.value.nextEpisode, premiumAccess, freeQualityCap)?.let {
            preresolveRungPrint(it)
        }
        for (handle in rungWarmHandles(videoScopeLadder(), premiumAccess, freeQualityCap)) {
            warmRungHandle(handle)
        }
    }

    /**
     * S-11 — pre-resolve one rung print: same call and ceiling as the top
     * link, stored in the rung map only on a non-empty answer, so a failed
     * or empty resolve leaves nothing stale behind. The winner's handle is
     * warmed too — the player's redirector then 302s from the banked
     * answer instead of live-resolving at load. A print already fresh (or
     * already in flight from a concurrent pass) is skipped, never re-asked.
     */
    private suspend fun preresolveRungPrint(print: RankedPrint): Boolean {
        if (!preresolvingReleaseIds.add(print.releaseId)) return false
        try {
            if (freshPreresolved(print.releaseId) != null) return true
            val result = fetchPlayV2Bundle(print) ?: return false
            if (result.bundle.renditions.isEmpty()) return false
            preresolvedRungs[print.releaseId] = PreresolvedRung(result, System.currentTimeMillis())
            result.bundle.renditions.firstOrNull()?.streamId
                ?.takeIf { it.isNotBlank() }
                ?.let { warmRungHandle(it) }
            return true
        } finally {
            preresolvingReleaseIds.remove(print.releaseId)
        }
    }

    /**
     * S-11 — renew the top link's bundle without touching its byte seed:
     * the load-time seed already ran for this print, so a refresh only
     * rewrites the three top-slot fields Play reads. A still-fresh top
     * bundle is left alone; a failed refresh leaves the old bundle in
     * place until it ages out, exactly as a failed first resolve does.
     */
    private suspend fun refreshTopPreresolve() {
        val layout = _uiState.value.layout ?: return
        val warm = bestPlayablePrintOf(layout, premiumAccess, freeQualityCap)
            ?.let { playStartPrint(layout, it, premiumAccess, freeQualityCap) } ?: return
        if (freshPreresolved(warm.releaseId) != null) return
        val result = fetchPlayV2Bundle(warm) ?: return
        if (result.bundle.renditions.isEmpty()) return
        preresolvedReleaseId = warm.releaseId
        preresolvedResult = result
        preresolvedAtMs = System.currentTimeMillis()
    }

    /**
     * S-11 — warm one redirector handle the way the Live TV and Downloads
     * warms do: a metadata-only `resolveStream` that makes the server
     * live-resolve and bank the answer, so the player's 302 comes from
     * cache. Deduped and capped ([PRERESOLVE_MAX_WARM_HANDLES]); a failed
     * warm marks nothing, so the refresh may retry it. Silent — Play
     * still works, it just waits on the first bytes again.
     */
    private suspend fun warmRungHandle(handle: String) {
        if (handle.isBlank()) return
        if (handle in warmedRungHandles) return
        if (warmedRungHandles.size >= PRERESOLVE_MAX_WARM_HANDLES) return
        val warmed = runCatching {
            withTimeout(PRERESOLVE_HANDLE_WARM_TIMEOUT_MS) { catalogRepository.resolveStream(handle) }
        }.isSuccess
        if (warmed) warmedRungHandles += handle
    }

    /**
     * S-11 — pre-resolve the next episode's print once it is known. The
     * load-time rung pass runs before resume lands, so the next episode is
     * usually still unknown then; resume landing is the moment it becomes
     * known, and this is the same hook the download re-prepare uses. A
     * target that did not move, or is already fresh, costs no call.
     */
    private fun maybePreresolveNextEpisode() {
        val layout = _uiState.value.layout ?: return
        val print = nextEpisodePrintToPreresolve(layout, _uiState.value.nextEpisode, premiumAccess, freeQualityCap)
            ?: return
        if (freshPreresolved(print.releaseId) != null) return
        viewModelScope.launch { preresolveRungPrint(print) }
    }

    /**
     * Verified-only downloads (Dec 2026): pre-verify this title's download
     * link in the background, as soon as the detail loads. The print is the
     * one the Download button would save ([downloadPreparePrint]); the call
     * is bounded by [DOWNLOAD_PREPARE_TIMEOUT_MS] (20 s — the backend
     * guarantees 15 s), and ANY failure — error, timeout, empty answer —
     * lands as [DownloadPrepareState.None]: a calm disabled "No download
     * available", never a toast, a popup, or a post-tap error. A reload or
     * a new title cancels the in-flight call; Kids Mode never fires one
     * (downloads are locked there, and the legacy rules already disable
     * the button). Play is untouched — this only ever gates Download.
     *
     * Season-scope prepare (Dec 2026): a series' prepare is the season's,
     * not just the next episode's. When the next episode has no verified
     * copy, the prepare probes the season's other episodes in order
     * ([seasonFallbackPrints], at most [SEASON_PREPARE_MAX_PROBES] extra
     * calls, inside the same 20 s ceiling) until one verifies — the
     * season then reads Ready with that episode's qualities, and the
     * sheet offers the whole season. When no episode verifies, the
     * verdict is honestly None: a season with no verified copy still
     * says "No verified copy to save right now."
     */
    private fun prepareDownloadForDetail() {
        downloadPrepareJob?.cancel()
        val state = _uiState.value
        if (state.kidsMode) {
            downloadPreparedReleaseId = null
            _uiState.update { it.copy(downloadPrepare = DownloadPrepareState.NotStarted) }
            publishPrimaryActions()
            return
        }
        val layout = state.layout ?: run {
            downloadPreparedReleaseId = null
            _uiState.update { it.copy(downloadPrepare = DownloadPrepareState.NotStarted) }
            publishPrimaryActions()
            return
        }
        // The prepare follows the picked band: a 720p pick verifies the
        // 720p print, not the top print (6 Dec 2026 — the fixed print
        // queued the 4K copy for a 720p pick). Auto / no pick keeps the
        // old behaviour (best print).
        val print = downloadPreparePrint(
            layout,
            state.nextEpisode,
            premiumAccess,
            freeQualityCap,
            band = state.selectedBand,
        ) ?: run {
            downloadPreparedReleaseId = null
            _uiState.update { it.copy(downloadPrepare = DownloadPrepareState.NotStarted) }
            publishPrimaryActions()
            return
        }
        downloadPreparedReleaseId = print.releaseId
        _uiState.update { it.copy(downloadPrepare = DownloadPrepareState.Loading) }
        publishPrimaryActions()
        downloadPrepareJob = viewModelScope.launch {
            val verdict = withTimeoutOrNull(DOWNLOAD_PREPARE_TIMEOUT_MS) {
                val first = catalogRepository.prepareDownload(
                    print.releaseId,
                    // Salaar (2026-11-12): a v2 detail's print id is a cat
                    // id, a v1 detail's a legacy id — the universe rides
                    // along here exactly as it does at Play-press time.
                    legacyReleaseId = workId < 0,
                )?.takeIf { it.ok }?.qualities.orEmpty()
                if (first.isNotEmpty()) {
                    return@withTimeoutOrNull DownloadPrepareState.Ready(
                        qualities = first,
                        verifiedEpisode = state.nextEpisode,
                        seasonVerified = layout.isSeriesLike,
                    )
                }
                // Season-scope prepare: the next episode has no verified
                // copy, so probe the season's other episodes in order
                // until one verifies. The first hit ends the probe —
                // the verdict is the season's, not a census of it.
                val next = state.nextEpisode
                if (layout.isSeriesLike && next != null) {
                    val season = layout.seasons.firstOrNull { it.number == next.first }
                    if (season != null) {
                        for ((episode, probePrint) in seasonFallbackPrints(
                            season,
                            next,
                            premiumAccess,
                            freeQualityCap,
                            band = state.selectedBand,
                        )) {
                            val qualities = catalogRepository.prepareDownload(
                                probePrint.releaseId,
                                legacyReleaseId = workId < 0,
                            )?.takeIf { it.ok }?.qualities.orEmpty()
                            if (qualities.isNotEmpty()) {
                                return@withTimeoutOrNull DownloadPrepareState.Ready(
                                    qualities = qualities,
                                    verifiedEpisode = episode,
                                    seasonVerified = true,
                                )
                            }
                        }
                    }
                }
                DownloadPrepareState.None
            } ?: DownloadPrepareState.None
            _uiState.update { it.copy(downloadPrepare = verdict) }
            publishPrimaryActions()
            // Revyl 3424: None is not terminal — the detail warm may
            // bank a copy seconds later (Play then works while Download
            // stayed disabled). One delayed re-prepare, same target only.
            if (verdict == DownloadPrepareState.None) {
                delay(30_000)
                if (downloadPreparedReleaseId == print.releaseId &&
                    _uiState.value.downloadPrepare == DownloadPrepareState.None
                ) {
                    downloadPreparedReleaseId = null
                    prepareDownloadForDetail()
                }
            }
        }
    }

    /**
     * Verified-only downloads (Dec 2026): re-verify when the download
     * target moved under the verdict. Resume landing after load can
     * advance the next episode — the prepare that fired at load then
     * covers an episode the button no longer saves, so a verdict for
     * the old target must not stand. A verdict for the current target
     * stands; anything else re-fires once for the new one. Called from
     * [loadResume], the only in-page change to the next episode.
     */
    private fun maybeReprepareDownload() {
        val state = _uiState.value
        val layout = state.layout ?: return
        val print = downloadPreparePrint(
            layout,
            state.nextEpisode,
            premiumAccess,
            freeQualityCap,
            band = state.selectedBand,
        ) ?: return
        if (print.releaseId == downloadPreparedReleaseId) return
        prepareDownloadForDetail()
    }

    /** Gap A2: the Wi-Fi pre-buffer for the pre-resolved winner. Silent by contract. */
    private suspend fun seedPreviewTopLink(best: RankedPrint, result: V2PlayResult) {
        val winner = result.bundle.renditions.firstOrNull() ?: return
        val playUrl = winner.playUrl?.takeIf { it.isNotBlank() } ?: return
        val handle = winner.streamId?.takeIf { it.isNotBlank() } ?: return
        val engine = CacheEngineHolder.engine ?: return
        val url = withVipPass(playUrl, runCatching { syncAccountRepository.currentVipPass() }.getOrNull())
        // Pre-resolve better (2026-11-13): remember the seed's key BEFORE
        // the engine call, so onCleared can cancel this exact preview even
        // if the seed is still in flight. The seed is a first seed — the
        // engine caps its first fill at the small window, and the player
        // extends it to the full ahead window when Play starts.
        val key = CacheSessionKey(renditionKey = handle, url = url)
        seededPreviewKey = key
        runCatching {
            engine.seedPreview(
                PreviewRequest(
                    key = key,
                    url = url,
                    expectedTotalBytes = best.sizeBytes?.takeIf { it > 0L },
                    resumable = winner.resumable,
                    printLabel = winner.label ?: best.rawTitle ?: "Top link",
                    firstSeed = true,
                    // DL-4 (7 Dec 2026): the work's title rides along — the
                    // first seed used to carry no title, so its row read
                    // "Untitled download" in the Downloads list.
                    title = downloadWorkTitle(_uiState.value.post),
                ),
            )
        }
    }

    // Review RISK-h: last external provider-page open, uptime millis —
    // the debounce for the double-open race (see playLadder).
    private var lastProviderOpenMs: Long = 0

    /**
     * Play one rung of the ladder. The rung's runner-ups and the ladder itself are staged
     * for the player first, so a CDN that refuses mid-play costs a silent hop instead of a
     * dialog, and a viewer who chose Auto can be moved along these same rungs by the
     * measured throughput — while the navigation route still carries one opaque handle only.
     */
    /**
     * Play one rung of a ladder. [ladder] is the ladder the rung came
     * from — the whole-work ladder for a movie, the episode's own ladder
     * for a series (2-button detail, P1 fix) — and [season]/[episode]
     * are the scope the rung belongs to, so the resume point and the
     * in-player switch are armed for the episode actually playing, not
     * for the whole work.
     */
    fun playLadder(
        option: QualityOption,
        external: Boolean = false,
        ladder: LadderForScope = _uiState.value.ladder,
        season: Int? = null,
        episode: Int? = null,
    ) {
        // Salaar (2026-11-12): a locked rung steps down to the best free rung
        // before any lock is shown — the lock is only the answer when no free
        // rung can play. A tap on 4K that would 402 at press time starts the
        // best free picture instead of burning the player's whole start
        // budget on copies that cannot play.
        val effective = if (isLocked(option)) {
            // Review RISK-d: the step-down still plays the best free
            // rung instead of blocking (Salaar, 2026-11-12), but it is
            // no longer silent — the viewer is told which rung actually
            // plays, so a premium tap never quietly becomes a lower
            // picture. Only the no-free-rung case shows the lock line.
            val stepped = stepDownRung(ladder, option, premiumAccess, freeQualityCap)
                ?: run {
                    _uiState.update { it.copy(actionMessage = VipQualityGate.lockedMessage(freeQualityCap)) }
                    endPlayResolve()
                    return
                }
            _uiState.update {
                it.copy(actionMessage = "Selected quality is premium - playing ${bandDisplayName(stepped.band)} instead.")
            }
            stepped
        } else {
            option
        }
        val title = _uiState.value.post?.let { it.cleanTitle ?: it.title } ?: "Stream"
        if (effective.streamId.isBlank()) {
            _uiState.update { it.copy(actionMessage = "Nothing playable on this rung yet.") }
            endPlayResolve()
            return
        }
        // A rung that is a page is not staged and not played: nothing starts, so there is no
        // resume point to write and no position for Auto to hop to. Staging it would put an HTML
        // page in the failover list the player walks when a CDN refuses.
        // Review RISK-h: the provider page opens externally, and this
        // path clears playStarting (Detail stays usable), so the tap
        // guard cannot debounce it — the open itself is debounced
        // instead: a second open within 2 s of the first is the same
        // tap, not intent.
        if (effective.isProviderPage) {
            val now = SystemClock.uptimeMillis()
            _uiState.update { it.copy(selectedBand = effective.band, playStarting = false, playProgress = null, playStage = null) }
            if (now - lastProviderOpenMs < 2_000) return
            lastProviderOpenMs = now
            viewModelScope.launch {
                _navEvents.emit(DetailNavigationEvent.OpenProviderPage(effective.streamId, title))
            }
            return
        }
        // Reverse reuse (8 Dec 2026): this rung is already on the device — play the
        // file, no network, no resolve, instant. The winner's handle first, then
        // its same-band runner-ups: any same-quality copy on the device is the
        // quality the tap asked for. The resume position rides along when the
        // resume names this same scope; any other scope starts at 0 and the
        // player still seeds from the file's own stored position.
        val localUri = (listOf(effective.streamId) + effective.backupHandles)
            .firstNotNullOfOrNull { localUriForHandle(_uiState.value.downloadedLocalUris, it) }
        if (localUri != null) {
            endPlayResolve()
            viewModelScope.launch {
                _navEvents.emit(
                    DetailNavigationEvent.PlayLocal(
                        localUri, title,
                        localPlayStartMs(_uiState.value.resume, season, episode),
                    ),
                )
            }
            return
        }
        PlayerSessionStore.Instance.stageFailover(effective.streamId, effective.backupHandles)
        stageAutoLadder(effective, ladder)
        // Screenshot pass 4 (1 Dec 2026): this is the one play path that
        // never wrote a watch-history row. The v2-bundle path writes it
        // in playLink, but this ladder path only staged the scope — so
        // every normal Play tap (the 2523 pass played Doraemon this way)
        // left Watch history empty, and the player's own position
        // updates had no row to move. The scope is the same one the
        // player reports resume points against, so write the row here.
        val scope = stageSyncScope(
            streamId = effective.streamId,
            // 2-button detail (Nov 2026, P1 fix): the scope is the
            // episode the rung belongs to — a series episode's resume
            // point belongs to the episode, not the whole work.
            season = season,
            episode = episode,
            // Every rung of this scope's ladder plus each rung's runner-ups: Auto moves
            // playback onto another address without coming back through this screen, and a
            // resume point belongs to the episode, not to whichever address served it.
            backupHandles = ladder.options.flatMap { listOf(it.streamId) + it.backupHandles },
        )
        rememberWatchStart(scope)
        _uiState.update { it.copy(selectedBand = effective.band) }
        // DT-1: everything is staged — the player handoff is next, so
        // the arc fills to its last stage before the nav event fires.
        advancePlayResolve(PlayResolveStage.STARTING_PLAYBACK)
        viewModelScope.launch {
            if (external && effective.playUrl != null) {
                _navEvents.emit(DetailNavigationEvent.OpenExternal(effective.streamId, effective.playUrl))
            } else if (effective.playsHere) {
                _navEvents.emit(DetailNavigationEvent.PlayStream(effective.streamId, title))
            } else {
                // Not a failure and not a silent no-op: the rung can be downloaded, and
                // saying so is the honest answer to a tap on a picture we cannot stream here.
                // Nothing plays, so the Play tap ends here.
                endPlayResolve()
                // 1-21: the rung's runner-ups ride along, so a playlist
                // winner can be substituted with a file copy.
                keep(effective.streamId, effective.title, effective.backupHandles)
            }
        }
    }

    /**
     * Hand the player the rungs Auto may move along, in the CURRENT scope only: a ladder is
     * per season/episode, and offering another episode's copies would be a lie about what
     * the viewer is watching. Bands and handles only — no addresses, nothing displayable.
     *
     * Auto is armed exactly when the tapped row IS the ladder's own auto pointer. A
     * hand-picked band is a decision, and a decision outranks any throughput estimate: the
     * director then reports the rung and never moves it.
     */
    private fun stageAutoLadder(
        option: QualityOption,
        ladder: LadderForScope = _uiState.value.ladder,
        // G5 (9 Dec 2026): null means "a tap chose this rung" — an explicit
        // start exactly when the tapped row is not the Auto row. The
        // Play-button path stages the WINNER's print band, not a tap, so it
        // passes false: the staged band must not outrank the auto default
        // in the player just because the winner happens to be 1080p.
        explicitStart: Boolean? = null,
    ) {
        val auto = isAutoRung(ladder, option)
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
                    // the format in plain words — never invented, never
                    // guessed. Null size means the row omits it.
                    sizeBytes = it.sizeBytes,
                    isHls = isHlsOption(it),
                    // G1: the rung's own per-URL headers ride the ladder
                    // into the player.
                    headers = it.headers,
                )
            }
        PlayerSessionStore.Instance.stageAutoLadder(
            streamId = option.streamId,
            rungs = rungs,
            startBand = option.band,
            auto = auto,
            // Frame-audit P2 (29 Nov 2026): a hand-picked band is an explicit
            // decision — the player must honour it, not silently cap it to
            // 480p under Data Saver. Only Auto's own pick may be capped.
            // G5 (9 Dec 2026): the caller says when the start is NOT a tap
            // (the Play-button winner path passes false); null keeps the
            // tap-path rule, explicit exactly when the row is not Auto.
            explicitStart = explicitStart ?: !auto,
        )
    }

    /**
     * Which work a launched rung is, in the only form the sync account accepts: the handle the
     * server minted for this post. Nothing is staged when the catalog named no handle, so a
     * deep-linked or un-named playback simply syncs nothing instead of guessing at an
     * identifier — the player reads these back from [PlayerSessionStore].
     *
     * A rung's silent runner-ups are staged under the same scope, because a CDN that refuses
     * moves playback onto one of them without anybody choosing a new work: the resume point
     * belongs to the episode, not to the address that happened to serve it.
     */
    private fun stageSyncScope(
        streamId: String,
        season: Int?,
        episode: Int?,
        backupHandles: List<String> = emptyList(),
    ): PlayerSessionStore.SyncScope? {
        val workRef = _uiState.value.post?.workRef?.takeIf { it.isNotBlank() } ?: return null
        val post = _uiState.value.post
        val scope = PlayerSessionStore.SyncScope(
            workRef = workRef,
            season = season ?: 0,
            episode = episode ?: 0,
            postId = post?.id ?: 0,
            workType = post?.contentType,
        )
        PlayerSessionStore.Instance.stageWorkRef(streamId = streamId, scope = scope)
        backupHandles.forEach { PlayerSessionStore.Instance.stageWorkRef(it, scope) }
        // D-35: stage the display metadata beside the scope, so the player can show
        // the poster behind its loading state instead of a black void. The poster is
        // the detail's own posterUrl; the cast is parsed the same way the detail
        // screen parses it (parseCastNames, cap 12).
        val meta = PlayerSessionStore.TitleMeta(
            posterUrl = post?.posterUrl,
            year = post?.year,
            castNames = parseCastNames(post?.castNames),
        )
        PlayerSessionStore.Instance.stageTitleMeta(streamId = streamId, meta = meta)
        backupHandles.forEach { PlayerSessionStore.Instance.stageTitleMeta(it, meta) }
        return scope
    }

    /** Play the best link this print offers. The server already ranked them. */
    fun playPrint(print: RankedPrint, external: Boolean = false) {
        // Salaar (2026-11-12): a locked best print steps down to the best free
        // print BEFORE any lock is shown — the lock is only the answer when no
        // free print can play. The old shape returned the lock here even while a
        // 720p copy of the same title sat playable.
        val start = playStartPrint(_uiState.value.layout, print, premiumAccess, freeQualityCap)
        if (start == null) {
            _uiState.update { it.copy(actionMessage = VipQualityGate.lockedMessage(freeQualityCap)) }
            endPlayResolve()
            return
        }
        if (start.releaseId != print.releaseId) {
            playPrint(start, external)
            return
        }
        val link = print.links.firstOrNull { it.playableHere } ?:
            print.links.firstOrNull { it.isProviderPage } ?:
            print.links.firstOrNull { it.keepable }
        if (link == null) {
            _uiState.update { it.copy(actionMessage = "Nothing playable on this print yet.") }
            endPlayResolve()
            return
        }
        // Reverse reuse (8 Dec 2026): a copy of this print is already on the device —
        // play the file instead of paying for the bundle call. Any link of the print
        // counts: every copy of a print is the same quality, so the first downloaded
        // handle is the quality the tap asked for. Same resume rule as playLadder.
        val localUri = print.links.firstNotNullOfOrNull {
            localUriForHandle(_uiState.value.downloadedLocalUris, it.streamId)
        }
        if (localUri != null) {
            endPlayResolve()
            // MM top-10 #6: this print launched — remember it for the next visit.
            rememberPlayedPrint(print, link)
            val title = _uiState.value.post?.let { it.cleanTitle ?: it.title } ?: "Stream"
            viewModelScope.launch {
                _navEvents.emit(
                    DetailNavigationEvent.PlayLocal(
                        localUri, title,
                        localPlayStartMs(_uiState.value.resume, print.season, print.episodeFrom),
                    ),
                )
            }
            return
        }
        // The server's own bundle first (plan §5 step 13): its winner is ranked from
        // the server's probes, and only it carries the print's coverage. Any failure
        // — a 403 while nginx still blocks the route, a timeout, a dead socket — falls
        // back to the client-side link above, so Play never gets slower or stricter
        // than it was. The ceiling is [PLAY_V2_TIMEOUT_MS]: the old 2 s timed out
        // a healthy call under load (the server alone pays 0.25-0.37 s of CPU per
        // request before the bundle reads), and the fallback is a cold single link
        // — strictly worse than the ranked bundle with its runner-ups.
        viewModelScope.launch {
            // Gap A2: the detail-open pre-resolve, when it is fresh and for
            // this very print — Play then starts on the bundle that is
            // already here instead of paying for the same call again.
            // S-11: the lookup now covers every pre-resolved rung, not
            // just the top link — the freshness rule is unchanged.
            val cached = freshPreresolved(print.releaseId)
            if (cached != null && playV2Bundle(cached, print, external)) {
                // MM top-10 #6: this print launched — remember it for the next visit.
                rememberPlayedPrint(print, link)
                return@launch
            }
            // DT-1: the bundle call is the one slow stage — publish it
            // before the call starts, never after; the cached path above
            // never reaches this line, so no arc is shown for a call
            // that never happened.
            advancePlayResolve(PlayResolveStage.FINDING_COPY)
            val v2 = runCatching {
                withTimeout(PLAY_V2_TIMEOUT_MS) {
                    catalogRepository.playV2(
                        print.releaseId,
                        prefer = DataSaver.playPrefer(dataSaver, onWifi),
                        // Salaar (2026-11-12): the id's universe is the
                        // detail's — a v2 detail's print id is a cat id, and
                        // sending it as legacy presses another title.
                        legacyReleaseId = workId < 0,
                    )
                }
            }.getOrNull()
            // Hybrid recipe engine (10 Dec 2026): a recipe-only answer
            // has no renditions — the file URL is minted at Play time —
            // so the gate accepts it on its recipes, not its renditions.
            val playedV2 = v2 != null && (v2.bundle.renditions.isNotEmpty() || v2.recipes.isNotEmpty()) &&
                playV2Bundle(v2, print, external)
            if (playedV2) {
                // MM top-10 #6: this print launched — remember it for the next visit.
                rememberPlayedPrint(print, link)
            }
            if (!playedV2) {
                // Salaar (2026-11-12): a premium print the server would not
                // bundle (the mint refuses it for a free caller) must step
                // down to the best free print instead of pressing this
                // print's own link — that link 402s at press time, and the
                // player then burns its whole watchdog budget on copies that
                // cannot play. The trigger is server truth, not the local
                // gate flag: the bundle came back empty for a premium print,
                // and the mint exempts a confirmed VIP, so an empty bundle
                // for a caller without confirmed VIP IS the gate refusing it
                // — whatever the flag said when this detail loaded. A VIP's
                // empty bundle is a transient or dead print, and the
                // fallback link is the right second chance for them.
                if (!serverVip &&
                    VipQualityGate.isPremiumResolution(print.resolution, freeQualityCap)
                ) {
                    val lower = stepDownPrint(
                        _uiState.value.layout, print, premiumAccess, freeQualityCap,
                    )
                    if (lower != null) {
                        playPrint(lower, external)
                        return@launch
                    }
                }
                // Gap A2 follow-up: the fallback used to launch with no
                // runner-ups, so a stall on this print could only retry the
                // same address. The print's own sibling copies ride along
                // now, and the player hops between them on a stall.
                // MM top-10 #6: this print launched — remember it for the next visit.
                rememberPlayedPrint(print, link)
                playLink(link, external, print.season, print.episodeFrom, siblingBackupHandles(print, link))
            }
        }
    }

    /**
     * Session 121 (P-26): play the best print of the loaded title — the hero's Watch
     * Now. The "best" is the same print the screen's own Play button offers
     * (highest `rankKey` across every print of the title), so the hero and the
     * details page never disagree about what plays. A title with no print, a
     * locked print, or a print with nothing playable degrades gracefully: the
     * viewer stays on the details page with the reason in front of them, because
     * `playPrint` says so instead of navigating anywhere.
     */
    fun playBest() {
        // Salaar (2026-11-13): Auto is the best print the caller may play —
        // a free viewer gets the best free print (720p on Salaar), never the
        // 2160p tier the server refuses to bundle. `playPrint` still steps
        // down as defence in depth.
        // MM top-10 #6: the remembered server first — the print that
        // actually played last visit, when it can still play now.
        val best = preferredPrintOf(_uiState.value.layout, rememberedPrint, premiumAccess, freeQualityCap)
            ?: bestPlayablePrintOf(_uiState.value.layout, premiumAccess, freeQualityCap)
        if (best == null) {
            _uiState.update { it.copy(actionMessage = "Nothing playable on this title yet.") }
            return
        }
        playPrint(best)
    }

    /**
     * Detail redesign (Nov 2026): a number tile on the season sub-page.
     * Plays the episode's best print that can actually start here — the
     * same rule the hero's Play button applies to the whole work. The
     * print's own season / episode ride along, so the resume point
     * belongs to the episode, not the address that served it. A tile with
     * nothing playable is dimmed and never calls this; a call that still
     * finds nothing says so instead of navigating anywhere.
     */
    fun playEpisode(season: Int, episode: Int) {
        val print = episodePlayPrint(_uiState.value.layout, season, episode)
        if (print == null) {
            // Season quality switch (Dec 2026): name the next episode
            // that does have a copy, so the viewer is never left at a
            // dead end.
            _uiState.update { it.copy(actionMessage = noCopyMessage(season, episode, forDownload = false)) }
            return
        }
        playPrint(print)
    }

    /**
     * Play the server's own bundle for this print (plan §5 step 13). The winner is
     * the server's best copy — ranked from its probes, not our formula — so it is
     * the handle that plays. Its runner-ups stage as the silent failover and its
     * coverage stages as the print's chapters, both under the winner's handle, so
     * the player reads them back without the route carrying anything new.
     * Returns false when the bundle cannot be played after all, so the caller falls
     * back to the client-side link instead of leaving the viewer with nothing.
     */
    /**
     * Hybrid recipe engine (10 Dec 2026): the runner for one play. Built
     * per play because the report call needs the live API client
     * (`apiProvider.current()` is suspend) — the runner itself holds no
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

    /**
     * Hybrid recipe engine (10 Dec 2026): launch a recipe-minted URL.
     * The minted URL is staged as a direct URL under a fresh key
     * (`direct-<uuid>`) — the same in-memory-only staging a pasted link
     * uses, so the address never enters the back stack, a deep link, or
     * a log — and the recipe's headers, coverage, segments and plan are
     * staged under the same key for the player to read when it opens it.
     * The `played` report goes out once the launch is issued (the mint
     * worked and play started); a player that then fails to load reports
     * through the service's own failover path.
     */
    private fun playRecipeMint(
        minted: MintedRecipe,
        plan: RecipePlan,
        runner: RecipeRunner,
        result: V2PlayResult,
        print: RankedPrint,
        external: Boolean,
    ): Boolean {
        val title = _uiState.value.post?.let { it.cleanTitle ?: it.title } ?: "Stream"
        val key = PlayerSessionStore.Instance.stageDirectUrl(minted.fileUrl)
        PlayerSessionStore.Instance.stageHeaders(key, minted.headers)
        PlayerSessionStore.Instance.stageCoverage(key, result.coverage)
        PlayerSessionStore.Instance.stageSegments(key, result.segments)
        PlayerSessionStore.Instance.stageRecipePlan(key, plan.copy(mintedRecipeId = minted.recipe.recipeId))
        val scope = stageSyncScope(key, print.season, print.episodeFrom)
        rememberWatchStart(scope)
        // G5 (9 Dec 2026): the winner's band is the print the server
        // ranked first — stage it as a non-explicit start, so the
        // player's auto default outranks it when Auto is on, exactly as
        // the candidate path does above.
        val scopeLadder = if (print.season != null && print.episodeFrom != null && !print.isPacked) {
            ladderForEpisode(print.season, print.episodeFrom)
        } else {
            _uiState.value.ladder
        }
        rungForBand(scopeLadder, print.resolution.wire)?.let {
            stageAutoLadder(it, scopeLadder, explicitStart = false)
        }
        advancePlayResolve(PlayResolveStage.STARTING_PLAYBACK)
        viewModelScope.launch {
            if (external) _navEvents.emit(DetailNavigationEvent.OpenExternal(key, minted.fileUrl))
            else _navEvents.emit(DetailNavigationEvent.PlayStream(key, title))
        }
        runner.reportPlayed(plan, minted.recipe)
        return true
    }

    private suspend fun playV2Bundle(result: V2PlayResult, print: RankedPrint, external: Boolean): Boolean {
        // Hybrid recipe engine (10 Dec 2026): a recipe answer mints at
        // Play time, never at pre-resolve time — the mint TTL is short
        // (minutes for some hosts), so a mint from the detail-open
        // pre-resolve would be dead by the tap. The mint runs here, in
        // the Play-press launch, before the candidate path below; a
        // recipe-only answer has no renditions at all, so the candidate
        // path would return false without ever trying.
        val plan = result.recipePlan()
        // Revyl 3424: a banked rendition in hand plays now; minting a
        // recipe first was a 0-20s tax. Mint only with no renditions.
        if (plan != null && result.bundle.renditions.isEmpty()) {
            val runner = recipeRunner()
            // The mint is bounded: past RECIPE_MINT_TIMEOUT_MS it is
            // abandoned and Play falls through to the candidate path, so
            // a dead recipe never holds the button. A timeout reports
            // nothing — no recipe failed, the walk simply ran out of time.
            val attempt = withTimeoutOrNull(RECIPE_MINT_TIMEOUT_MS) { runner.mintForPlay(plan) }
            when (attempt) {
                is RecipeRunner.MintAttempt.Minted -> {
                    if (playRecipeMint(attempt.minted, plan, runner, result, print, external)) {
                        return true
                    }
                }
                is RecipeRunner.MintAttempt.AllFailed -> {
                    // Fall through to the candidate path when the server
                    // also sent candidates; a recipe-only answer lands
                    // on the "No verified copy" exit below.
                }
                null -> {
                    // Mint timed out: same fall-through as all-failed.
                }
            }
        }
        val winner = result.bundle.renditions.firstOrNull() ?: return false
        val streamId = winner.streamId?.takeIf { it.isNotBlank() } ?: return false
        val playUrl = winner.playUrl?.takeIf { it.isNotBlank() } ?: return false
        PlayerSessionStore.Instance.stageFailover(
            streamId,
            result.bundle.renditions.drop(1).mapNotNull { it.streamId },
        )
        PlayerSessionStore.Instance.stageCoverage(streamId, result.coverage)
        // Gap A3: the winner's subtitle tracks ride the handle the same way
        // its coverage does — the player stamps them onto the rendition
        // when it opens the handle. A track with no URL can never be
        // fetched, so it is dropped here rather than staged to fail on.
        PlayerSessionStore.Instance.stageTracks(
            streamId,
            winner.tracks.mapNotNull { track ->
                val url = track.url?.takeIf { it.isNotBlank() } ?: return@mapNotNull null
                SubtitleTrackInfo(
                    language = track.language,
                    kind = track.kind,
                    url = url,
                    format = track.format,
                    isDefault = track.isDefault,
                    forced = track.forced,
                )
            },
        )
        // MX #4: the winner's Skip Intro / Skip Recap windows ride the
        // handle the same way its coverage does — the player stamps them
        // onto the bundle when it opens the handle. An empty list stages
        // nothing: no segments, no button.
        PlayerSessionStore.Instance.stageSegments(streamId, result.segments)
        // G1 (9 Dec 2026): the v2 bundle's own per-URL headers ride the
        // handle the same way its coverage and tracks do — the player
        // stamps them onto the rendition when it opens the handle. Every
        // rendition stages its own, so a backup hop that re-opens a
        // runner-up still finds that copy's headers. Empty stages
        // nothing: a link the server sent no headers for plays exactly
        // as before.
        result.bundle.renditions.forEach { rendition ->
            val id = rendition.streamId?.takeIf { it.isNotBlank() } ?: return@forEach
            PlayerSessionStore.Instance.stageHeaders(id, rendition.headers)
        }
        val link = RankedLink(
            streamId = streamId,
            linkId = winner.linkId?.toInt(),
            // A stream candidate is, by the server's own verdict, playable and not
            // dead — the dead ones never reach this list. Anything else would be
            // the client re-judging the server's ranking.
            health = LinkState.ACTIVE,
            ephemeral = winner.ephemeral,
            resumable = winner.resumable,
            playUrl = playUrl,
            label = winner.label,
            // kind is not served on a rendition: the playability alone decides
            // whether this is a page, and a stream candidate never is one.
            kind = null,
            playability = winner.playability,
            score = winner.linkScore,
        )
        // Session 153: stage the gated ladder's rungs for the winner's band
        // before playing, so a 402 on this print steps down to the next rung
        // instead of giving up. Only `playLadder` staged one before, so the
        // Play-button path had no step-down plan at all — a gated handle
        // that reached the player burned the whole start budget. The winner's
        // band is the print's resolution band; a rung with no band match
        // stages nothing, and the player falls back to its own failover.
        // 2-button detail (Nov 2026, P1 fix): the whole-work ladder is
        // EMPTY for a multi-episode series, so staging from it armed no
        // switch at all. Resolve the ladder for this print's own episode
        // instead — a pack (one file for the whole season) keeps the old
        // behaviour, because another episode's copies would be the wrong
        // content at a different quality.
        val scopeLadder = if (print.season != null && print.episodeFrom != null && !print.isPacked) {
            ladderForEpisode(print.season, print.episodeFrom)
        } else {
            _uiState.value.ladder
        }
        // G5 (9 Dec 2026): the winner's band is the print the server
        // ranked first, not a rung the viewer tapped — stage it as a
        // non-explicit start, so the player's auto default (phone 720p)
        // outranks it when Auto is on instead of starting at 1080p.
        rungForBand(scopeLadder, print.resolution.wire)?.let {
            stageAutoLadder(it, scopeLadder, explicitStart = false)
        }
        playLink(link, external, print.season, print.episodeFrom)
        return true
    }

    /**
     * Nothing is resolved here: the server hands us an opaque handle plus OUR OWN redirector
     * for it, and the 302 happens at playback time. A link without either is not a link.
     *
     * [season] / [episode] are the scope this row belongs to, when the caller knows it. They
     * decide which resume point the player looks up, so an unknown scope is passed on as the
     * card's own rather than as a guess of 0/0.
     */
    fun playLink(link: RankedLink, external: Boolean = false, season: Int? = null, episode: Int? = null, backupHandles: List<String> = emptyList()) {
        val title = _uiState.value.post?.let { it.cleanTitle ?: it.title } ?: "Stream"
        val playUrl = link.playUrl
        if (link.streamId.isBlank() || playUrl.isNullOrBlank()) {
            _uiState.update { it.copy(actionMessage = "This option is download-only.") }
            endPlayResolve()
            return
        }
        // Nothing plays here, so nothing is staged: no resume scope, no Continue-watching row,
        // no position lookup waiting on bytes that will never arrive. The provider's page opens
        // instead, and the viewer leaves this screen having watched nothing on our side.
        if (link.isProviderPage) {
            viewModelScope.launch {
                _navEvents.emit(DetailNavigationEvent.OpenProviderPage(link.streamId, title))
            }
            return
        }
        // Gap A2 follow-up: this is the fallback path (the server bundle failed
        // or timed out), and it used to launch a bare single-rendition bundle —
        // the 20 s watchdog could only retry the same slow address and then give
        // up, while sibling copies of the print sat unused. Stage the
        // caller-supplied runner-ups so a stall hops within the rung instead.
        // Only staged when non-empty: the v2-bundle caller already staged its
        // own runner-ups before reaching here, and an empty list would wipe
        // them (`stageFailover` replaces).
        if (backupHandles.isNotEmpty()) {
            PlayerSessionStore.Instance.stageFailover(link.streamId, backupHandles)
        }
        val scope = stageSyncScope(
            link.streamId,
            season,
            episode,
        )
        rememberWatchStart(scope)
        // DT-1: the handoff is next — the arc fills to its last stage
        // before the nav event fires (a no-op when no Play tap is in
        // flight, e.g. a sheet row played directly).
        advancePlayResolve(PlayResolveStage.STARTING_PLAYBACK)
        viewModelScope.launch {
            if (external) _navEvents.emit(DetailNavigationEvent.OpenExternal(link.streamId, playUrl))
            else _navEvents.emit(DetailNavigationEvent.PlayStream(link.streamId, title))
        }
    }

    /**
     * Put this scope at the top of Continue watching the moment playback is launched. The row
     * carries the catalog title and art so the rail never has to guess what a handle means;
     * [PlayerViewModel] owns the position from here on. A work the server could not name has
     * no handle, so there is no row to write — the player's own in-memory resume still works.
     */
    private fun rememberWatchStart(scope: PlayerSessionStore.SyncScope?) {
        val bound = scope ?: return
        val post = _uiState.value.post ?: return
        val title = post.cleanTitle?.takeIf { it.isNotBlank() } ?: post.title
        val now = System.currentTimeMillis()
        viewModelScope.launch {
            watchHistoryDao.insertIfAbsent(
                WatchHistoryEntity(
                    workRef = bound.workRef,
                    postId = post.id,
                    title = title,
                    posterUrl = post.posterUrl?.takeIf { it.isNotBlank() },
                    seasonNumber = bound.season,
                    episodeNumber = bound.episode,
                    positionMs = 0L,
                    durationMs = 0L,
                    updatedAt = now,
                    imdbRating = post.imdbRating,
                ),
            )
            // A row that already existed keeps its position but still moves to the top and
            // picks up art the detail screen may have learned since it was first written.
            watchHistoryDao.touch(
                workRef = bound.workRef,
                season = bound.season,
                episode = bound.episode,
                postId = post.id,
                title = title,
                posterUrl = post.posterUrl?.takeIf { it.isNotBlank() },
                imdbRating = post.imdbRating,
                updatedAt = now,
            )
        }
    }

    fun keepPrint(print: RankedPrint) {
        // MX #7 — Kids Lock: downloads are a locked surface.
        if (_uiState.value.kidsMode) {
            _uiState.update { it.copy(actionMessage = "Downloads are locked in Kids Mode.") }
            return
        }
        if (!VipQualityGate.allowsResolution(print.resolution, premiumAccess)) {
            _uiState.update { it.copy(actionMessage = VipQualityGate.lockedMessage(freeQualityCap)) }
            return
        }
        // Wi-Fi-only is a gate, not a suggestion: starting a hundreds-of-megabytes
        // download on mobile data by accident is the expensive mistake it exists
        // to prevent. The message says where the switch lives, so the viewer is
        // never left guessing why the tap did nothing.
        // Data Saver mode (Dec 2026): Wi-Fi preference — this gate no
        // longer refuses here. The target (HLS engine vs device file) is
        // only known after the metadata ask in keep(), and the two targets
        // differ: a device-file keep proceeds and the download service
        // defers it to Wi-Fi, while an HLS keep still refuses. So the
        // gate lives in startKeep, target-aware, and this tap proceeds
        // to keep().
        val link = print.links.firstOrNull { !it.streamId.isBlank() && !it.isPageLink }
        if (link == null) {
            _uiState.update {
                it.copy(
                    actionMessage = if (print.links.any { row -> row.isPageLink }) PAGE_NOT_A_FILE
                    else "Nothing to download on this print yet.",
                )
            }
            return
        }
        keep(
            handle = link.streamId,
            printLabel = print.qualityLabel.orEmpty(),
            // 1-21: the print's other copies, so a playlist first link can
            // be substituted with the first other copy that resolves to a file.
            backupHandles = print.links
                .filter { it.streamId.isNotBlank() && !it.isPageLink && it.streamId != link.streamId }
                .map { it.streamId },
        )
    }

    /**
     * Submits a genuine broken-stream or load failure report to the server
     * (never exposes raw upstream URLs or host names). Uses `reportLink`
     * when a stream handle is loaded and `submitContact` with valid server
     * categories (`"bug"` on detail load failure, `"content"` on stream issue).
     */
    fun reportBrokenStream(note: String = "") {
        val current = _uiState.value
        if (current.isReportingIssue) return
        _uiState.update { it.copy(isReportingIssue = true) }
        viewModelScope.launch {
            val title = current.post?.cleanTitle?.takeIf(String::isNotBlank)
                ?: current.post?.title
                ?: current.fallbackPost?.cleanTitle?.takeIf(String::isNotBlank)
                ?: current.fallbackPost?.title
                ?: "Title"
            val idTag = when {
                workId > 0L -> "work=$workId"
                resolvedPostId > 0 -> "post=$resolvedPostId"
                else -> "unknown"
            }
            val layout = current.layout
            val sampleHandle = layout?.workPrints?.firstOrNull()?.links?.firstOrNull()?.streamId
                ?: layout?.seasons?.firstOrNull()?.episodes?.firstOrNull()?.prints?.firstOrNull()?.links?.firstOrNull()?.streamId
            val cleanNote = note.trim()
            val linkReported = if (!sampleHandle.isNullOrBlank()) {
                catalogRepository.reportLink(
                    handle = sampleHandle,
                    event = "dead_manual",
                    error = cleanNote.ifBlank { "user_reported_broken" },
                )
            } else {
                false
            }
            val bodyParts = buildList {
                add("Title: $title ($idTag)")
                current.error?.let { add("Load error: $it") }
                if (cleanNote.isNotBlank()) add("Viewer note: $cleanNote")
                else add("Reported broken stream from detail screen.")
            }
            val contactSaved = catalogRepository.submitContact(
                category = if (current.error != null) "bug" else "content",
                subject = "Broken stream report: $title",
                body = bodyParts.joinToString("\n"),
                accountHint = null,
            )
            _uiState.update {
                it.copy(
                    isReportingIssue = false,
                    actionMessage = if (contactSaved || linkReported) {
                        "Thanks — we've sent your report."
                    } else {
                        "Couldn't send the report right now. Please try again."
                    },
                )
            }
        }
    }
}

/** How many runner-ups a playlist primary may resolve while looking for a file (1-21). */
internal const val MAX_KEEP_BACKUP_RESOLVES = 3

/**
 * Lane 3 (7 Dec 2026): how many runner-ups a non-resumable FILE primary
 * may resolve while looking for a resumable one. Six, not three: the
 * first resumable 720p runner-up for Toy Story 5 (print 4730) sits at
 * backup index 5 of the rung — live-measured 7 Dec — and the old bound
 * of three only ever tried the two non-resumable 4710 copies and one
 * dead 4733 link, so the preference never fired. The loop still stops
 * at the first resumable winner, so the bound is only paid when no
 * runner-up in the window resumes.
 */
internal const val MAX_KEEP_RESUMABLE_RESOLVES = 6

/**
 * Which handle a download tap actually downloads, and on which system.
 * [handle] is the primary handle, or the first runner-up that resolved to
 * a real file; [remainingBackups] are the runner-ups not yet tried, for the
 * device-file path's retry failover. [primaryResolveFailed] is true when
 * the primary metadata ask itself failed, so the caller can say so out
 * loud instead of leaving a dead first tap silent.
 */
internal data class KeepDownloadChoice(
    val handle: String,
    val target: KeepTarget,
    val sizeBytes: Long?,
    val resumable: Boolean,
    val remainingBackups: List<String>,
    val primaryResolveFailed: Boolean,
    /**
     * Reuse-proven-play-link (Dec 2026): the resolved descriptor of the
     * handle this choice names — the primary's, or the winning
     * runner-up's — so the download path reuses the metadata ask
     * already paid instead of asking again. Null when the choice was
     * made without a descriptor (a failed primary ask). The pairing is
     * the caller's contract: the descriptor names the chosen handle,
     * never another copy's (the server mints fresh handles per resolve,
     * so the descriptor carries no field that names the asked handle).
     */
    val meta: StreamResponse? = null,
)

/**
 * The backup-substitution decision (1-21), pure so a unit test pins every
 * branch without a ViewModel. A user download must land in MediaStore —
 * the keep engine is the wrong engine for a user tap — so when the primary
 * descriptor is a playlist and a runner-up resolves to a real file, the
 * file runner-up wins: the download is that handle, on the device-file
 * path, with its own size and resumable flag, and the runner-ups after it
 * ride along for retry failover. A runner-up only counts when its
 * descriptor routes to DeviceFile AND its substitution, if any, is
 * acceptable for the picked [band] (see [StreamResponse.substitutionAcceptableFor] —
 * the 1-2 rule: never fetch a different file than the viewer picked, with
 * a same-quality substitution the one exception the server itself names).
 * When no runner-up names a file, the playlist primary stands and the
 * keep engine is the unchanged fallback; when the primary is already a
 * file, it stands and every runner-up rides along for retry failover; a
 * failed primary ask falls through to the device path exactly as before.
 */
internal fun chooseKeepDownload(
    primaryHandle: String,
    primaryMeta: StreamResponse?,
    backups: List<Pair<String, StreamResponse?>>,
    /** The picked band ("720p"), or null when the caller never named one — null keeps the strict 1-2 rule. */
    band: String? = null,
): KeepDownloadChoice {
    val primaryTarget = if (primaryMeta != null && primaryMeta.success) {
        keepTargetFor(primaryMeta.mimeType, primaryMeta.kind, primaryMeta.fileSizeBytes)
    } else {
        KeepTarget.DeviceFile
    }
    val primaryFailed = primaryMeta == null
    if (primaryTarget != KeepTarget.EngineHls) {
        // 7 Dec 2026 (build 2817): a file primary that cannot resume yields
        // to a resumable runner-up. The 720p copy's upstream ignores Range,
        // so a pause restarts the whole download from zero; a resumable
        // runner-up is a download the viewer can actually pause and resume.
        // The non-resumable primary rides along last — a download that
        // completes beats none — after every runner-up that was not tried.
        if (primaryMeta?.resumable != true) {
            for ((index, backup) in backups.withIndex()) {
                val (backupHandle, backupMeta) = backup
                if (backupMeta == null || !backupMeta.success || backupMeta.streamId == null) continue
                if (keepTargetFor(backupMeta.mimeType, backupMeta.kind, backupMeta.fileSizeBytes) != KeepTarget.DeviceFile) continue
                if (!backupMeta.substitutionAcceptableFor(backupHandle, band)) continue
                if (backupMeta.resumable != true) continue
                return KeepDownloadChoice(
                    handle = backupHandle,
                    target = KeepTarget.DeviceFile,
                    sizeBytes = backupMeta.fileSizeBytes?.takeIf { it > 0 },
                    resumable = true,
                    remainingBackups = backups.drop(index + 1).map { it.first } + primaryHandle,
                    primaryResolveFailed = primaryFailed,
                    meta = backupMeta,
                )
            }
        }
        return KeepDownloadChoice(
            handle = primaryHandle,
            target = KeepTarget.DeviceFile,
            sizeBytes = primaryMeta?.fileSizeBytes?.takeIf { it > 0 },
            resumable = primaryMeta?.resumable ?: false,
            remainingBackups = backups.map { it.first },
            primaryResolveFailed = primaryFailed,
            meta = primaryMeta,
        )
    }
    for ((index, backup) in backups.withIndex()) {
        val (backupHandle, backupMeta) = backup
        if (backupMeta == null || !backupMeta.success || backupMeta.streamId == null) continue
        if (keepTargetFor(backupMeta.mimeType, backupMeta.kind, backupMeta.fileSizeBytes) != KeepTarget.DeviceFile) continue
        if (!backupMeta.substitutionAcceptableFor(backupHandle, band)) continue
        return KeepDownloadChoice(
            handle = backupHandle,
            target = KeepTarget.DeviceFile,
            sizeBytes = backupMeta.fileSizeBytes?.takeIf { it > 0 },
            resumable = backupMeta.resumable ?: false,
            remainingBackups = backups.drop(index + 1).map { it.first },
            primaryResolveFailed = primaryFailed,
            meta = backupMeta,
        )
    }
    return KeepDownloadChoice(
        handle = primaryHandle,
        target = KeepTarget.EngineHls,
        sizeBytes = primaryMeta?.fileSizeBytes?.takeIf { it > 0 },
        resumable = primaryMeta?.resumable ?: false,
        remainingBackups = emptyList(),
        primaryResolveFailed = primaryFailed,
        meta = primaryMeta,
    )
}

/** Which download system owns a copy. */
enum class KeepTarget {
    DeviceFile,
    EngineHls,
    /**
     * HLS-to-file (9 Dec 2026): a segmented playlist the viewer chose to "Save as file" —
     * a real `.mp4`/`.ts` file in Movies/RaddStream, fetched by [HlsFileDownloader].
     * Explicit only: nothing routes here without the viewer's own choice, and the mime
     * gate that refuses playlists as files still stands for every other path.
     */
    HlsFile,
}

/**
 * Reuse-proven-play-link (Dec 2026): the rung facts a Download tap
 * already knows from the prepare answer — the rung's size, and whether
 * its bytes are ciphertext. A tap that cannot say whether its copy is
 * ciphertext must not skip the resolve that would have said so, so a
 * caller without these facts passes null and the fast path stands down.
 */
internal data class PlayingRungFacts(
    /** The rung's known total from prepare. Null when prepare named none. */
    val sizeBytes: Long?,
    /** The rung's decrypt scheme ("aes-ctr") when its bytes are ciphertext. Null = plain bytes. */
    val decrypt: String?,
)

/**
 * Reuse-proven-play-link (Dec 2026): the Download tap for the rung the
 * viewer is already streaming. The player IS the proof — its handle,
 * kind, mime, protocol and resumable flag are the descriptor a resolve
 * would have fetched — so the tap costs zero metadata asks: the choice
 * carries a descriptor built from the player's own values into the
 * download path, and the server still verifies at download-press time,
 * so verified-only holds.
 *
 * Null when the tap is not on the playing handle (no playback, a
 * different handle), when the caller cannot name the rung's facts, or
 * when the copy is ciphertext: a ciphertext download needs the decrypt
 * node + key the resolve answer carries, and the player never holds
 * them, so the fast path stands down and the normal resolve fetches
 * them. Pure, so a unit test pins every branch without a ViewModel.
 */
internal fun playingKeepChoice(
    handle: String,
    playback: PlaybackInfo?,
    facts: PlayingRungFacts?,
    backupHandles: List<String> = emptyList(),
): KeepDownloadChoice? {
    val playing = playback ?: return null
    // The caller must know the rung's facts: a tap that cannot say
    // whether its copy is ciphertext must not skip the resolve that
    // would have said so.
    val known = facts ?: return null
    if (playing.streamId != handle) return null
    // A ciphertext copy's download needs the decrypt node + key the
    // resolve answer carries — the player never holds them — so the
    // fast path stands down and the normal resolve fetches them.
    if (!known.decrypt.isNullOrBlank()) return null
    val target = when (playing.protocol?.lowercase()) {
        "hls", "dash" -> KeepTarget.EngineHls
        else -> keepTargetFor(playing.mimeType, playing.kind, known.sizeBytes)
    }
    val meta = StreamResponse(
        success = true,
        streamHandle = handle,
        kind = playing.kind,
        mimeType = playing.mimeType,
        fileSizeBytes = known.sizeBytes?.takeIf { it > 0 },
        resumable = playing.resumable,
        // G1: the playing link's own headers ride the download — a
        // header-gated copy downloads with the same headers it played with.
        headers = playing.httpHeaders,
    )
    return KeepDownloadChoice(
        handle = handle,
        target = target,
        sizeBytes = known.sizeBytes?.takeIf { it > 0 },
        resumable = playing.resumable,
        remainingBackups = if (target == KeepTarget.EngineHls) emptyList() else backupHandles,
        primaryResolveFailed = false,
        meta = meta,
    )
}

/**
 * HLS-to-file (9 Dec 2026): whether a download tap offers the viewer the choice between
 * the engine keep and "Save as file". Only a genuine playlist (EngineHls) has anything
 * to choose — a file keep has one path, and the choice is the explicit gate that keeps
 * the mime gate honest: HLS never becomes a public file without the viewer asking for
 * it. Pure, so a unit test pins it without a ViewModel.
 */
internal fun hlsFileChoiceOffered(target: KeepTarget): Boolean =
    target == KeepTarget.EngineHls

/**
 * Which download system owns a copy, from its resolved descriptor — not its mime alone.
 * (1-20: a mime-only rule routed a file link with an mpegurl mime to the keep engine.)
 * A segmented playlist goes to the keep engine, which fetches segments; everything else stays
 * a device file. The rule is the engine's own [KeepIdentity.linkKindFor], so the
 * detail screen and the engine can never disagree about what HLS is.
 */
internal fun keepTargetFor(
    mimeType: String?,
    kind: String? = null,
    fileSizeBytes: Long? = null,
): KeepTarget =
    if (KeepIdentity.linkKindFor(mimeType, null, kind, fileSizeBytes) == CacheCoordinator.KIND_HLS) {
        KeepTarget.EngineHls
    } else {
        KeepTarget.DeviceFile
    }

/**
 * Screenshot pass 3 (30 Nov 2026): the work title a download row is
 * filed under. The Detail keep paths wrote `post.cleanTitle ?: post.title`
 * inline — a blank `cleanTitle` (an empty string, not null) passed
 * through as `""`, and the repository then normalised a blank title to
 * the literal "Video", which the row paints as "Untitled download" (the
 * four untitled rows on build 2484). Blank-safe here: the cleaned title
 * when it has content, else the raw title, else the "Stream" fallback the
 * null-post path always used. Pure, so a unit test pins the blank case
 * without a ViewModel. Two overloads because Detail's state holds a
 * [PostDetail] while the tests (and any list caller) hold a [Post] —
 * both carry the same two title fields, and both go through the one
 * core below. Used by both Detail keep call sites
 * ([DetailViewModel.keep] and the batch keep).
 */
internal fun downloadWorkTitle(post: Post?): String =
    downloadWorkTitle(post?.cleanTitle, post?.title)

internal fun downloadWorkTitle(detail: PostDetail?): String =
    downloadWorkTitle(detail?.cleanTitle, detail?.title)

private fun downloadWorkTitle(cleanTitle: String?, title: String?): String =
    cleanTitle?.takeIf { it.isNotBlank() }
        ?: title?.takeIf { it.isNotBlank() }
        ?: "Stream"

/**
 * One scope's progress, as an episode row shows it. `fraction` is null when
 * the file never reported a duration — the row paints no bar rather than
 * inventing one. `watched` is true only when the viewer ran to the end, not
 * when they merely opened it.
 */
data class EpisodeProgress(
    val fraction: Float?,
    val watched: Boolean,
    val remainingLabel: String?,
)

/** The Resume button's target: the latest scope this device stopped in. */
data class ResumePoint(
    val season: Int,
    val episode: Int,
    val positionMs: Long,
    val durationMs: Long,
) {
    /** "Resume S1:E3 · 23 min left", or "Resume · 23 min left" for a whole work. */
    val label: String
        get() = "Resume" +
            (ContinueWatchingTile.scopeLabel(season, episode)?.let { " $it" } ?: "") +
            (ContinueWatchingTile.progressLabel(positionMs, durationMs)?.let { " · $it" } ?: "")
}

/**
 * The latest resumable row, newest first — a finished row is not a resume.
 * `rows` arrives newest first from the DAO; a caller passing them in any
 * other order gets the first resumable row of the list it gave.
 */
fun resumePointFor(rows: List<WatchHistoryEntity>): ResumePoint? {
    val row = rows.firstOrNull { it.resumable } ?: return null
    return ResumePoint(row.seasonNumber, row.episodeNumber, row.positionMs, row.durationMs)
}

/**
 * Reverse reuse (8 Dec 2026): the local file for a play tap, or null.
 * A rung whose handle is already on this device plays the file — no
 * network, no resolve, instant. A rung with no local file streams as
 * before. The map is handle-keyed, so a 720p file never answers a
 * 1080p tap: the tap streams the quality it asked for. A blank stored
 * URI is not a file.
 */
fun localUriForHandle(downloadedLocalUris: Map<String, String>, streamId: String): String? =
    downloadedLocalUris[streamId]?.takeUnless { it.isBlank() }

/**
 * Reverse reuse (8 Dec 2026): the resume position a local play must
 * start from, or 0. The position belongs to the episode, not the file:
 * it applies only when the resume names the same scope the tap is
 * about to play (same season/episode, or a whole-work resume for a
 * tap that names no episode). A resume for another episode never moves
 * a local play — that tap starts at 0 and the resume stays where it
 * belongs. The caller still merges with the file's own stored position
 * (the player takes the newer of the two), so this is a candidate,
 * never an override.
 */
fun localPlayStartMs(resume: ResumePoint?, season: Int?, episode: Int?): Long {
    if (resume == null) return 0L
    if (season == null && episode == null) {
        // A tap that names no episode (a movie): only a whole-work
        // resume (season 0, episode 0) applies.
        return if (resume.season == 0 && resume.episode == 0) resume.positionMs else 0L
    }
    return if (resume.season == season && resume.episode == episode) resume.positionMs else 0L
}

/** One entry per watched scope, keyed by (season, episode). */
fun episodeProgressFor(rows: List<WatchHistoryEntity>): Map<Pair<Int, Int>, EpisodeProgress> =
    rows.associate { row ->
        val watched = row.durationMs > 0L &&
            row.positionMs >= row.durationMs - WatchHistoryEntity.END_GUARD_MS
        (row.seasonNumber to row.episodeNumber) to EpisodeProgress(
            fraction = ContinueWatchingTile.progressFraction(row.positionMs, row.durationMs),
            watched = watched,
            // A watched episode has nothing left to promise: "Less than a minute left"
            // under a full bar is a lie about a finished episode.
            remainingLabel = if (watched) null
                else ContinueWatchingTile.progressLabel(row.positionMs, row.durationMs),
        )
    }

/** The print the Resume button would play, or null when it has none. */
fun resumePrintFor(layout: ReleaseLayout, resume: ResumePoint?): RankedPrint? {
    if (resume == null) return null
    return if (resume.season > 0 && resume.episode > 0) {
        layout.seasons
            .firstOrNull { it.number == resume.season }
            ?.episodes?.firstOrNull { it.numberWithinSeason == resume.episode }
            ?.bestPrint
    } else {
        layout.workPrints.maxByOrNull { it.rankKey }
    }
}

/**
 * Detail redesign (Nov 2026): the Cast icon's gate — a receiver is
 * discoverable on this network AND the server's chromecast switch is on.
 * Either fact alone shows nothing: a switch with no TV is a dead button,
 * and a TV with the switch off is a promise the server will refuse.
 * Pure so a test can pin the gate without a ViewModel.
 */
internal fun castAvailableFor(devicesAvailable: Boolean, featureEnabled: Boolean): Boolean =
    devicesAvailable && featureEnabled

/**
 * Detail redesign (Nov 2026): the print a season-page tile plays — the
 * episode's best print that can actually start here (plays on this
 * device, or opens the provider's own page), highest rank first. The
 * layout is already the gated one, so a VIP-locked copy never wins for
 * a free viewer. Null when the episode has no such print: the tile
 * shows dimmed and never calls play. Pure so a test can pin it without
 * a ViewModel.
 */
internal fun episodePlayPrint(layout: ReleaseLayout?, season: Int, episode: Int): RankedPrint? =
    layout?.seasons
        ?.firstOrNull { it.number == season }
        ?.episodes?.firstOrNull { it.numberWithinSeason == episode }
        ?.prints?.filter { it.playableHere || it.opensProviderPage }
        ?.maxByOrNull { it.rankKey }

/** "2 h 10 m", "1 h 40 m", "96 min" — null when the server sent no runtime. */
fun formatRuntimeMinutes(minutes: Int?): String? {
    if (minutes == null || minutes <= 0) return null
    return if (minutes < 60) "$minutes min"
    else {
        val hours = minutes / 60
        val rest = minutes % 60
        if (rest == 0) "$hours h" else "$hours h $rest m"
    }
}

/**
 * Filters related titles so the currently viewed work (matched by id, workRef,
 * or normalized title+year) and duplicate works never repeat in the Similar rail.
 *
 * Revyl 3395 (f8): the server files one TMDB poster path on several
 * unrelated works (Inception, The Marvels, Captain Marvel, Monster Island
 * and America Is Sinking all carry
 * .../t/p/original/7ULXMNvmZSi13zN3EZjz8wbER9B.jpg), so a rail of
 * different titles can still paint the same poster three times — which
 * reads as a duplicate bug. A rail keeps one card per poster image too:
 * a candidate whose poster was already kept is dropped, whatever its
 * title. A blank poster URL tracks nothing (a missing poster is not a
 * duplicate).
 */
internal fun filterSimilarTitles(candidates: List<Post>, current: PostDetail): List<Post> {
    val selfTitle = current.cleanTitle?.takeIf { it.isNotBlank() } ?: current.title
    // workKey prefers the work ref, so a candidate without one never matches
    // a current title that has one — the title+year key must be tracked too,
    // or "Jawan!" would show as similar to "Jawan". Both keys go in the seen
    // set, for the current title and for every kept candidate.
    val selfKey = UserWords.workKey(current.workRef, selfTitle, current.year)
    val selfTitleKey = UserWords.workKey(null, selfTitle, current.year)
    val seen = mutableSetOf(selfKey, selfTitleKey)
    val seenPosters = mutableSetOf<String>()
    val out = ArrayList<Post>(candidates.size)
    for (post in candidates) {
        if (current.id > 0 && post.id == current.id) continue
        if (!current.workRef.isNullOrBlank() && post.workRef == current.workRef) continue
        val key = UserWords.workKey(post.workRef, post.displayTitle, post.year)
        val titleKey = UserWords.workKey(null, post.displayTitle, post.year)
        if (key in seen || titleKey in seen) continue
        val posterKey = posterIdentity(post.posterUrl)
        if (posterKey != null && !seenPosters.add(posterKey)) continue
        seen.add(key)
        seen.add(titleKey)
        out.add(post)
    }
    return out
}

/**
 * The visual identity of a poster URL for rail dedupe: the URL lowercased
 * with a TMDB size segment collapsed, so one image filed at two sizes
 * (`/t/p/w342/x.jpg` vs `/t/p/original/x.jpg`) still reads as one
 * poster. Other hosts keep their full URL — only the TMDB size segment
 * is normalized, so two different images never share a key. Null for a
 * blank URL (a missing poster is not a duplicate).
 */
internal fun posterIdentity(url: String?): String? {
    val trimmed = url?.trim()?.takeIf { it.isNotBlank() }?.lowercase() ?: return null
    return trimmed.replace(Regex("/t/p/[^/]+/"), "/t/p/")
}
