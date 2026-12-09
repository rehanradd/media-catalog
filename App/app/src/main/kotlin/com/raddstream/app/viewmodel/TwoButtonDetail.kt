package com.raddstream.app.viewmodel

import com.raddstream.app.data.downloads.DeviceDownload
import com.raddstream.app.data.downloads.DeviceDownloadState
import com.raddstream.app.network.models.OptionGroup
import com.raddstream.app.network.models.VerifiedDownloadQuality
import com.raddstream.app.player.DataSaver
import com.raddstream.app.player.LadderForScope
import com.raddstream.app.player.QualityLadder
import com.raddstream.app.player.QualityOption
import com.raddstream.app.player.StreamCategory
import com.raddstream.app.player.autoStartOrder
import com.raddstream.app.player.qualityCostPerHour

/**
 * 2-button detail page (Nov 2026): the pure decision layer behind the
 * Play / Download redesign. The detail page shows exactly two buttons —
 * ▶ Play and ⬇ Download — and every quality choice lives in the
 * selector chips and one [QualitySheetState] (one component, three modes:
 * PLAY, DOWNLOAD, and BROWSE, which only picks a band and starts
 * nothing). Nothing here touches the network or a repository: the
 * ViewModel computes the ladder, these functions turn it into rows,
 * labels and decisions, and the screen paints them. Pure so
 * TwoButtonDetailTest pins every branch without a ViewModel.
 *
 * Rules the rows must never break (report §6.5, §8):
 * - never show a host name, site name, URL, codec, source tag, rank
 *   score, handle, or HLS/m3u8/bitrate/cache/resolve jargon;
 * - never invent a size or a download time — unknown means the line is
 *   omitted, never guessed;
 * - VIP rows are shown greyed and locked, never hidden;
 * - a dead band is greyed and not tappable, never a row that fails;
 * - exactly one Recommended row per sheet.
 */

/** Best-first band order for the sheet. Unknown bands keep server order, last. */
internal val SHEET_BAND_ORDER = listOf("2160p", "1080p", "720p", "480p", "sd", "unspecified")

/** Number + plain word, never a number alone and never a word alone. */
fun bandDisplayName(band: String): String = when (band.trim().lowercase()) {
    "2160p", "4k", "uhd" -> "4K Ultra HD"
    "1080p" -> "1080p Full HD"
    "720p" -> "720p HD"
    "480p" -> "480p"
    "sd" -> "SD"
    else -> band
}

/** What this band is good for, in plain words. Null when the band is unknown. */
fun bestForLine(band: String): String? = when (band.trim().lowercase()) {
    "2160p", "4k", "uhd" -> "Best for TV"
    "1080p" -> "Sharp on big screens"
    "720p" -> "Best for phones"
    "480p" -> "Good on slow data"
    "sd" -> "Saves the most space"
    else -> null
}

/** True when this rung's winner is an HLS playlist stream (a manifest, not a file). */
fun isHlsOption(option: QualityOption): Boolean =
    option.streamCategory?.kind == StreamCategory.Kind.INSTANT_STREAM

enum class QualitySheetMode {
    PLAY,
    DOWNLOAD,

    /**
     * Audit Detail #1 (Nov 2026): pick-only — the Video row opens the
     * sheet to CHOOSE a quality, not to start anything. Rows tap to
     * select the band (Auto included) and close; nothing plays, nothing
     * saves. The rows are the PLAY rows (Auto leads, same locked/dead
     * rules); the Recommended marker is the current selection.
     */
    BROWSE,
}

enum class SeriesDownloadKind { NEXT_EPISODE, WHOLE_SEASON }

/** One of the two top rows of a series Download sheet. */
data class SeriesDownloadRow(
    val kind: SeriesDownloadKind,
    val label: String,
    val detail: String,
)

/** One episode of a batch download: the band is chosen once, for all of them. */
data class BatchEpisodeTarget(
    val season: Int,
    val episode: Int,
)

/** One row of the season screen's "Download an episode" sheet. */
data class EpisodeDownloadRow(
    val season: Int,
    val episode: Int,
    /** The size the server named for this episode's best copy — null when it named none. */
    val sizeBytes: Long?,
    /** True when this episode's best copy is already on this device. */
    val downloaded: Boolean,
)

/**
 * Everything the Quality Sheet needs, as one state. [ladder] is the
 * scope the sheet is about — the whole work for a movie, one episode
 * for a series. [nextEpisodeRow] / [wholeSeasonRow] are the series
 * Download top rows; [batchEpisodes] is set only for a batch download,
 * where the band is picked once for every episode in the list.
 */
data class QualitySheetState(
    val mode: QualitySheetMode,
    val ladder: LadderForScope,
    /** The row the sheet opens pre-selected: AUTO in PLAY, the recommended band in DOWNLOAD. */
    val recommendedBand: String?,
    /** Series context: the episode this sheet is about. Null for a movie / whole work. */
    val season: Int? = null,
    val episode: Int? = null,
    val nextEpisodeRow: SeriesDownloadRow? = null,
    val wholeSeasonRow: SeriesDownloadRow? = null,
    val wholeSeasonNumber: Int? = null,
    val batchEpisodes: List<BatchEpisodeTarget>? = null,
    /** Batch download (Phase 1): the bands every ticked episode has a copy in, best first. */
    val batchBands: List<String>? = null,
    /**
     * The quality rows, computed when the sheet opens from the ladder,
     * the mode and the viewer's entitlement — empty for series and
     * batch sheets, which render their own rows instead.
     */
    val rows: List<QualitySheetRow> = emptyList(),
    /** The title the sheet is about, for its subtitle. */
    val title: String? = null,
)

/** One row of the Quality Sheet, already decided — the screen only paints it. */
data class QualitySheetRow(
    val band: String,
    val title: String,
    /** DOWNLOAD only: the measured size, or null when the server never named one. */
    val sizeLine: String?,
    /** PLAY only: the app's own guide cost per hour, or null when the table has none. */
    val dataPerHour: String?,
    val bestFor: String?,
    /** "· 2 more versions if this one fails" — the safety net, never a count to pick from. */
    val copiesNote: String?,
    val isAuto: Boolean,
    val isRecommended: Boolean,
    val isLocked: Boolean,
    /** No winner at all: greyed, "No working link", not tappable. */
    val isDead: Boolean,
    val isHls: Boolean,
    val isProviderPage: Boolean,
    /** DOWNLOAD only, HLS bands: "Save for offline" instead of a size. */
    val downloadNote: String?,
    val option: QualityOption?,
)

/**
 * The rows of one Quality Sheet, best first. Auto leads in PLAY and
 * BROWSE; DOWNLOAD has no Auto row — a download is one fixed file. A
 * locked row is shown greyed (never hidden); a dead row is shown greyed
 * and not tappable; a provider-page row opens the provider's page.
 * In BROWSE the Recommended marker is the current selection
 * ([selectedBand], AUTO when nothing is picked); in PLAY it is Auto,
 * in DOWNLOAD the recommended band.
 */
fun sheetRowsFor(
    ladder: LadderForScope,
    mode: QualitySheetMode,
    premiumAccess: Boolean,
    freeQualityCap: String,
    selectedBand: String? = null,
): List<QualitySheetRow> {
    val recommended = recommendedBandFor(ladder, mode, premiumAccess, freeQualityCap, selectedBand)
    val rows = mutableListOf<QualitySheetRow>()
    if ((mode == QualitySheetMode.PLAY || mode == QualitySheetMode.BROWSE) && ladder.autoOption != null) {
        rows += QualitySheetRow(
            band = LadderForScope.AUTO,
            title = "Auto",
            sizeLine = null,
            dataPerHour = null,
            bestFor = "Best picture your connection can handle. Changes by itself.",
            copiesNote = null,
            isAuto = true,
            isRecommended = recommended == LadderForScope.AUTO,
            isLocked = false,
            isDead = false,
            isHls = false,
            isProviderPage = false,
            downloadNote = null,
            option = null,
        )
    }
    val ordered = ladder.options.sortedWith(
        compareBy { option ->
            val index = SHEET_BAND_ORDER.indexOf(option.band.trim().lowercase())
            if (index < 0) Int.MAX_VALUE else index
        },
    )
    for (option in ordered) {
        val locked = !VipQualityGate.allowsBand(option.band, premiumAccess, freeQualityCap) ||
            (!premiumAccess && VipQualityGate.isPremiumLabel(option.title, freeQualityCap))
        val dead = option.streamId.isBlank()
        val hls = isHlsOption(option)
        rows += QualitySheetRow(
            band = option.band,
            title = bandDisplayName(option.band),
            // Frame-audit D2 (29 Nov 2026): a download row whose size the
            // server never named says so — "Size shows once downloading"
            // — instead of a blank where the size should be. The size
            // itself is the ladder's measured one when present (a resolve
            // per row before the sheet would stall the sheet for seconds
            // per option); the live bytes + speed arrive the moment the
            // download starts, on the Detail banner and the Downloads row.
            sizeLine = if (mode == QualitySheetMode.DOWNLOAD && !hls) {
                option.sizeLine ?: "Size shows once downloading"
            } else {
                null
            },
            dataPerHour = if (mode == QualitySheetMode.PLAY || mode == QualitySheetMode.BROWSE) qualityCostPerHour(option.band) else null,
            bestFor = bestForLine(option.band),
            copiesNote = if (option.copies > 1) {
                val extra = option.copies - 1
                "· $extra more ${if (extra == 1) "version" else "versions"} if this one fails"
            } else {
                null
            },
            isAuto = false,
            isRecommended = (mode == QualitySheetMode.DOWNLOAD || mode == QualitySheetMode.BROWSE) && option.band == recommended,
            isLocked = locked,
            isDead = dead,
            isHls = hls,
            isProviderPage = option.isProviderPage,
            downloadNote = if (mode == QualitySheetMode.DOWNLOAD && hls) "Save for offline" else null,
            option = option,
        )
    }
    return rows
}

/**
 * The row the sheet opens pre-selected. PLAY: Auto (the ladder's own
 * pointer, or its best playable rung). DOWNLOAD: 720p when a free copy
 * exists at that band, else the best free band that does. BROWSE: the
 * current selection when it still names a rung in this scope, else
 * Auto. Null when the ladder has nothing at all.
 */
fun recommendedBandFor(
    ladder: LadderForScope,
    mode: QualitySheetMode,
    premiumAccess: Boolean,
    freeQualityCap: String,
    selectedBand: String? = null,
): String? {
    if (ladder.isEmpty) return null
    if (mode == QualitySheetMode.PLAY) return LadderForScope.AUTO
    if (mode == QualitySheetMode.BROWSE) {
        return selectedBand?.takeIf { band -> ladder.options.any { it.band == band } }
            ?: LadderForScope.AUTO
    }
    val free = ladder.options.filter { option ->
        VipQualityGate.allowsBand(option.band, premiumAccess, freeQualityCap) &&
            !( !premiumAccess && VipQualityGate.isPremiumLabel(option.title, freeQualityCap) )
    }
    val pool = free.ifEmpty { ladder.options }
    return pool.firstOrNull { it.band.trim().lowercase() == "720p" }?.band
        ?: pool.firstOrNull { it.playsHere }?.band
        ?: pool.firstOrNull()?.band
}

/**
 * Audit Detail #1 (Nov 2026): the Video row's value for one scope's
 * ladder — the band the viewer picked, or what Auto reaches when
 * nothing is picked. Null when the scope has nothing playable to
 * choose from, so the row hides instead of offering a choice that
 * cannot play. A picked band that no longer plays here falls back to
 * Auto rather than stranding the row on a dead rung.
 *
 * Frame-audit P2 (29 Nov 2026): the row shows what actually plays. A
 * picked band is an explicit tap, and the player now honours it — so
 * the picked band IS what plays. Auto's pick, though, is capped to
 * 480p on mobile data while Data Saver is on ([dataSaverCapped] true),
 * so the row says "Auto · starts at 480p" instead of promising the
 * ceiling ("up to 1080p") while the first frame plays at 480p.
 */
fun videoQualityTextFor(
    ladder: LadderForScope,
    selectedBand: String?,
    dataSaverCapped: Boolean = false,
): String? {
    val playable = ladder.options.filter { it.playsHere && it.streamId.isNotBlank() && !it.isProviderPage }
    if (playable.isEmpty()) return null
    val picked = selectedBand?.takeIf { it != LadderForScope.AUTO }
        ?.let { band -> playable.firstOrNull { it.band == band } }
    if (picked != null) return picked.band
    val best = ladder.effectiveAutoBand ?: playable.first().band
    return if (dataSaverCapped) "Auto · starts at 480p" else "Auto · up to $best"
}

/**
 * Audit Detail #2 (Nov 2026): the Download button's label — the cost
 * before the tap, never after. The band is the viewer's pick when one
 * is set, else the sheet's recommended band; the size is the server's
 * own size line, omitted when it named none — never invented. A series
 * names its episode, so the tap's target is unambiguous.
 */
fun downloadLabelFor(
    band: String?,
    sizeLine: String?,
    season: Int?,
    episode: Int?,
    downloaded: Boolean,
): String {
    if (downloaded) return "✓ Downloaded"
    return buildString {
        append("Download")
        if (season != null && episode != null) append(" S$season:E$episode")
        if (band != null) append(" · $band")
        if (sizeLine != null) append(" · $sizeLine")
    }
}

/**
 * Verified-only downloads (Dec 2026): the Download button's exact labels
 * while a prepare is in flight / answered with nothing. Single source of
 * truth — the ViewModel publishes them and the screen keys its pill
 * rendering off them, so the two can never spell the state differently.
 */
const val DOWNLOAD_PREPARING_LABEL = "Preparing download..."
const val DOWNLOAD_NONE_LABEL = "No download available"

/**
 * Verified-only downloads (Dec 2026): where the Download button's verdict
 * stands. The button is the prepare's answer, never the ladder's guess:
 * Loading disables it, Ready enables it, None disables it with a calm
 * "No download available" — no toast, no popup, no post-tap error.
 * NotStarted means no prepare ran at all (no print to verify, or Kids
 * Mode, where downloads are locked) and the legacy button rules apply.
 */
sealed interface DownloadPrepareState {
    data object NotStarted : DownloadPrepareState
    data object Loading : DownloadPrepareState
    data class Ready(
        val qualities: List<VerifiedDownloadQuality>,
        /**
         * Season-scope prepare (Dec 2026): the episode these qualities
         * verify, for a series (season, episode). The next episode when
         * it verified directly; a later episode when the season
         * fallback found the verified copy there. Null for a movie,
         * and for a verdict that predates the season scope.
         */
        val verifiedEpisode: Pair<Int, Int>? = null,
        /**
         * Season-scope prepare (Dec 2026): true when the current season
         * has at least one verified episode — the next episode, or a
         * fallback one. A series Ready always carries this; a movie
         * never does.
         */
        val seasonVerified: Boolean = false,
    ) : DownloadPrepareState
    data object None : DownloadPrepareState
}

/**
 * Verified-only downloads (Dec 2026): the Download button's label,
 * enabled state and hint from the prepare verdict. A title already on
 * this device and Kids Mode keep their existing behaviour untouched —
 * the prepare never fires for either — and NotStarted falls back to the
 * legacy ladder rules, so a title with nothing to verify behaves
 * exactly as it did before prepare existed.
 */
fun downloadButtonState(
    downloadedUri: String?,
    kidsMode: Boolean,
    prepare: DownloadPrepareState,
    legacyLabel: String,
    legacyEnabled: Boolean,
    legacyHint: String?,
    isSeriesLike: Boolean,
    /** The next unwatched episode, for the season-scope hint below. Null for a movie. */
    nextEpisode: Pair<Int, Int>? = null,
): Triple<String, Boolean, String?> {
    if (downloadedUri != null) return Triple(legacyLabel, legacyEnabled, legacyHint)
    if (kidsMode) return Triple(legacyLabel, false, "Downloads are off in Kids Mode.")
    return when (prepare) {
        DownloadPrepareState.NotStarted -> Triple(legacyLabel, legacyEnabled, legacyHint)
        DownloadPrepareState.Loading -> Triple(DOWNLOAD_PREPARING_LABEL, false, null)
        is DownloadPrepareState.Ready -> Triple(
            "Download",
            true,
            if (isSeriesLike) {
                // Season-scope prepare: the hint names what the tap can
                // actually save. When the next episode itself verified,
                // both rows are on offer; when only a later episode
                // verified, the sheet offers the whole season alone.
                // A verdict with no episode (predating the season
                // scope) keeps the old hint.
                if (prepare.verifiedEpisode != null && prepare.verifiedEpisode != nextEpisode) {
                    "Save the whole season."
                } else {
                    "Save the next episode or the whole season."
                }
            } else null,
        )
        DownloadPrepareState.None -> Triple(
            DOWNLOAD_NONE_LABEL,
            false,
            "No verified copy to save right now.",
        )
    }
}

/**
 * Detail-load follow-up (7 Dec 2026): what a Download tap does when the
 * prepare verdict is not Ready. Pure, so the branches pin in tests and
 * the ViewModel only applies them.
 *
 * The case it exists for: a detail reload that fails resets the verdict
 * to NotStarted (a stale Ready must never enable the button for a title
 * its own prepare never answered) while the page keeps the last good
 * post and layout — so the button stays enabled under the legacy rules
 * and the tap used to die in openDownloadSheet with no feedback at all
 * (three dead taps on the build-2826 device proof, on a page showing
 * "Showing saved details"). A tap never silently dies now: a failed
 * load retries the load, a missing verdict re-fires the prepare, and a
 * no-copy verdict says so. Ready always opens the sheet, even when a
 * stale error is set — the verdict is valid for the kept layout.
 */
enum class DownloadTapAction {
    /** The prepare verdict is Ready — open the sheet. */
    OPEN_SHEET,
    /** The page's load failed — retry the load first. */
    RETRY_LOAD,
    /** The prepare answered with no verified copy — say so. */
    SHOW_NO_COPY,
    /** No verdict yet — re-fire the prepare and say so. */
    REPREPARE,
}

/** Plain-words messages for the non-sheet [DownloadTapAction]s. */
const val DOWNLOAD_TAP_RETRY_LOAD_MESSAGE = "Couldn't load this title — trying again."
const val DOWNLOAD_TAP_NO_COPY_MESSAGE = "No verified copy to save right now."
const val DOWNLOAD_TAP_REPREPARE_MESSAGE = "Still checking this download — try again in a moment."

fun downloadTapAction(prepare: DownloadPrepareState, hasLoadError: Boolean): DownloadTapAction =
    when {
        prepare is DownloadPrepareState.Ready -> DownloadTapAction.OPEN_SHEET
        hasLoadError -> DownloadTapAction.RETRY_LOAD
        prepare is DownloadPrepareState.None -> DownloadTapAction.SHOW_NO_COPY
        else -> DownloadTapAction.REPREPARE
    }

/**
 * Verified-only downloads (Dec 2026): the prepare answer as picker rows,
 * in the server's best-first order. An entry without a quality or without
 * a handle is dropped — a row with no handle cannot download, and a row
 * with no band has no name — so the sheet can never offer a quality the
 * prepare did not return. The filename rides along verbatim for the
 * download; the size is the server's own, omitted when it named none.
 *
 * Lane 3 (7 Dec 2026): the rung's runner-ups ride along per band
 * ([backupsByBand], from the v2 ladder for this scope) so the tap-time
 * keep can prefer a resumable copy over the prepare-verified primary.
 * Before this the options carried no backups at all, and the resumable
 * preference never had a candidate to pick — the 2820 device proof
 * restarted every resume from near zero for exactly this reason.
 * A band with no ladder entry keeps no backups, as before.
 */
fun verifiedDownloadOptions(
    qualities: List<VerifiedDownloadQuality>,
    backupsByBand: Map<String, List<String>> = emptyMap(),
): List<QualityOption> =
    qualities.mapNotNull { quality ->
        val band = quality.quality?.trim()?.takeIf { it.isNotEmpty() } ?: return@mapNotNull null
        val handle = quality.streamId?.trim()?.takeIf { it.isNotEmpty() } ?: return@mapNotNull null
        QualityOption(
            band = band,
            title = bandDisplayName(band),
            streamId = handle,
            // The download path asks our own redirector by handle, never
            // by a stored play URL — and the prepare answer carries none.
            playUrl = null,
            sizeBytes = quality.sizeBytes?.takeIf { it > 0 },
            backupHandles = backupsByBand[band]
                ?.filter { it.isNotBlank() && it.trim() != handle }
                .orEmpty(),
            // The handle is the same kind /api/v2/play returns in its
            // tiers, so it names a playable copy; these options only ever
            // feed the DOWNLOAD sheet, never Play. Resumability is
            // unknown until the tap-time resolve re-reads it — the keep
            // path learns the real value then, so false here claims
            // nothing.
            playsHere = true,
            resumable = false,
            // One verified copy, not a band with runner-ups: no "N more
            // copies" note on the row.
            copies = 1,
            isProviderPage = false,
            fileName = quality.filename?.trim()?.takeIf { it.isNotEmpty() },
        )
    }

/**
 * Verified-only downloads (Dec 2026): the prepare answer as the ladder
 * the DOWNLOAD sheet renders. Auto points at the first (best) verified
 * quality, so the sheet's recommendation and the next-episode row agree
 * with the server's order instead of re-ranking it.
 */
fun verifiedDownloadLadder(
    qualities: List<VerifiedDownloadQuality>,
    backupsByBand: Map<String, List<String>> = emptyMap(),
): LadderForScope {
    val options = verifiedDownloadOptions(qualities, backupsByBand)
    return LadderForScope(
        options = options,
        autoBand = options.firstOrNull()?.band,
        downloadOnlyBands = emptyList(),
    )
}

/**
 * APP-02 (Phase 4, review RISK-a): the band the DOWNLOAD sheet
 * recommends — the viewer's own pick when it names an unlocked,
 * playable chip on this ladder, else [recommendedBandFor]'s answer.
 * The pick is validated against the chips, never trusted blind: a
 * locked or stale band falls back to the ladder's own recommendation,
 * so the sheet never recommends a copy the viewer cannot save.
 */
fun downloadRecommendedBand(
    ladder: LadderForScope,
    selectedBand: String?,
    premiumAccess: Boolean,
    freeQualityCap: String,
): String? {
    val resolved = resolveSelectedBand(
        qualityChipsFor(ladder, premiumAccess, freeQualityCap),
        selectedBand,
    )
    return if (resolved != LadderForScope.AUTO) resolved
    else recommendedBandFor(ladder, QualitySheetMode.DOWNLOAD, premiumAccess, freeQualityCap)
}

/**
 * The ladder for one episode's scope, gated for this viewer. This is
 * the P1 fix (report §2, P1): the detail screen builds its ladder as
 * the whole work's scope, which is EMPTY for a multi-episode series —
 * so a series episode staged no ladder at all and the player offered
 * no quality switch. Resolving the scope per episode is what arms it.
 */
fun ladderForEpisodeScope(
    optionGroups: List<OptionGroup>,
    season: Int,
    episode: Int,
    premiumAccess: Boolean,
    freeQualityCap: String,
): LadderForScope = VipQualityGate.gate(
    QualityLadder.forNumberedScope(optionGroups, season, episode),
    premiumAccess,
    freeQualityCap,
)

// ── APP-01 + APP-02 (Phase 4): one-click play + visible quality control ──

/**
 * APP-01: the rung the first tap plays — Auto's rung when it plays here,
 * else the first playable rung in ladder order, else null. Never a
 * provider page, never a blank handle. The gate is never re-decided here:
 * the ladder is already gate-adjusted, and Auto's pointer already points
 * at the best rung this viewer may take.
 */
fun firstTapOption(ladder: LadderForScope): QualityOption? {
    val auto = ladder.autoOption
    if (auto != null && auto.playsHere && !auto.isProviderPage && auto.streamId.isNotBlank()) {
        return auto
    }
    // The fallback is Auto's order too, not the server order: a mislabeled
    // first rung (a 2160p file that is really 480p) must not be the answer
    // just because the pointer named a rung that cannot play here.
    return autoStartOrder(ladder.options)
        .firstOrNull { it.playsHere && !it.isProviderPage && it.streamId.isNotBlank() }
}

/**
 * APP-02: the rung an explicit band pick means on this ladder — the
 * picked rung when it plays here, else null. Auto falls through to
 * [firstTapOption]; a stale pick (the scope changed) or a pick that
 * cannot play here never strands the tap.
 */
fun selectedRungFor(ladder: LadderForScope, band: String?): QualityOption? {
    val option = ladder.optionFor(band) ?: return null
    return option.takeIf { it.playsHere && !it.isProviderPage && it.streamId.isNotBlank() }
}

// ── Season quality switch (Dec 2026): one band per episode ──

/**
 * Season quality switch (Dec 2026): the band one episode row will
 * play. Precedence: the episode's own pick (set from its row chip or
 * its play sheet) → the whole-work pick (the Video row) → Auto.
 * A pick only counts when it names a playable rung on THIS episode's
 * ladder — a stale pick (the scope changed) or a band this episode
 * has no copy in falls through, never strands the tap. An explicit
 * pick is the viewer's decision and is never capped; only Auto starts
 * low on mobile data with Data Saver on. Null when the ladder has no
 * playable rung at all — the caller then falls back to the print path.
 */
fun resolveEpisodePlayBand(
    ladder: LadderForScope,
    episodeBand: String?,
    selectedBand: String?,
    dataSaver: Boolean,
    onWifi: Boolean,
): String? {
    val playable = ladder.options.filter { it.playsHere && !it.isProviderPage && it.streamId.isNotBlank() }
    if (playable.isEmpty()) return null
    val bands = playable.map { it.band }
    val pick = listOf(episodeBand, selectedBand).firstNotNullOfOrNull { band ->
        if (band == null || band == LadderForScope.AUTO) null
        else bands.firstOrNull { it.equals(band, ignoreCase = true) }
    }
    if (pick != null) return pick
    val autoBand = ladder.effectiveAutoBand ?: bands.first()
    return DataSaver.capBand(autoBand, bands, dataSaver, onWifi)
}

/**
 * Season quality switch (Dec 2026): the short label the episode
 * row's quality chip shows — the band it will play ("720p"), or
 * "Auto · 720p" when Auto chose it. Null when the episode has no
 * playable rung: the row shows "No copy" instead.
 */
fun episodePlayBandChipLabel(
    ladder: LadderForScope,
    episodeBand: String?,
    selectedBand: String?,
    dataSaver: Boolean,
    onWifi: Boolean,
): String? {
    val band = resolveEpisodePlayBand(ladder, episodeBand, selectedBand, dataSaver, onWifi) ?: return null
    val explicit = listOf(episodeBand, selectedBand).any { pick ->
        pick != null && pick != LadderForScope.AUTO && pick.equals(band, ignoreCase = true)
    }
    return if (explicit) band else "Auto · $band"
}

/**
 * Season quality switch (Dec 2026): the band a batch / whole-season
 * download opens pre-selected on — 720p when every episode has it,
 * pulled down to 480p on mobile data with Data Saver on (a season
 * download is the heaviest thing the app does, so the default saves
 * data first), else the best band every episode shares. Null when
 * there is no band to offer.
 */
fun batchRecommendedBand(
    bands: List<String>,
    dataSaver: Boolean,
    onWifi: Boolean,
): String? {
    if (bands.isEmpty()) return null
    val preferred = if (bands.any { it.equals("720p", ignoreCase = true) }) "720p" else bands.first()
    return DataSaver.capBand(preferred, bands, dataSaver, onWifi)
}

/**
 * Season quality switch (Dec 2026): the next episode after the given
 * one (same season first, then later seasons) that has a copy, or null
 * when none does. [hasCopy] is the caller's ladder check, so this
 * stays pure and testable. The no-copy message names this episode, so
 * the viewer is never left at a dead end.
 */
fun nextEpisodeWithCopy(
    layout: ReleaseLayout?,
    season: Int,
    episode: Int,
    hasCopy: (Int, Int) -> Boolean,
): Pair<Int, Int>? {
    val seasons = layout?.seasons ?: return null
    seasons.firstOrNull { it.number == season }
        ?.episodes
        ?.filter { it.numberWithinSeason > episode }
        ?.sortedBy { it.numberWithinSeason }
        ?.firstOrNull { hasCopy(season, it.numberWithinSeason) }
        ?.let { return season to it.numberWithinSeason }
    seasons.filter { it.number > season }
        .sortedBy { it.number }
        .forEach { later ->
            later.episodes.sortedBy { it.numberWithinSeason }
                .firstOrNull { hasCopy(later.number, it.numberWithinSeason) }
                ?.let { return later.number to it.numberWithinSeason }
        }
    return null
}

/** One chip of the detail quality selector: a playable band, and whether this viewer may take it. */
data class QualityChip(
    val band: String,
    val option: QualityOption,
    val isLocked: Boolean,
)

/**
 * APP-02: the selector's chips, best first (ladder order) — one per
 * playable band. Locked bands stay visible, marked locked (never
 * hidden, same rule as the sheet); dead bands (nothing playable) and
 * provider pages are omitted — a chip must never offer a copy that
 * cannot play.
 *
 * Detail-crash NPE (2026-11-28, Revyl trace): the cap is nullable
 * because a caller can still hold it before its async load lands — the
 * first downloads emit during DetailViewModel init once reached here
 * with a null cap and killed the process. A null cap reads as the
 * shipped "480p" default (the same default ServerSettingsRepository
 * applies), never as a crash.
 */
fun qualityChipsFor(
    ladder: LadderForScope,
    premiumAccess: Boolean,
    freeQualityCap: String?,
): List<QualityChip> = ladder.options
    .filter { it.playsHere && !it.isProviderPage && it.streamId.isNotBlank() }
    .map { option ->
        val cap = freeQualityCap ?: "480p"
        QualityChip(
            band = option.band,
            option = option,
            isLocked = !VipQualityGate.allowsBand(option.band, premiumAccess, cap) ||
                (!premiumAccess && VipQualityGate.isPremiumLabel(option.title, cap)),
        )
    }

/**
 * APP-02: the selection the chips honour — the picked band when it names
 * a chip this viewer may take, else [LadderForScope.AUTO]. A stale band
 * (the scope changed under it) or a band that has become locked resolves
 * to Auto, never to nothing.
 */
fun resolveSelectedBand(chips: List<QualityChip>, band: String?): String {
    if (band == null || band == LadderForScope.AUTO) return LadderForScope.AUTO
    return if (chips.any { it.band == band && !it.isLocked }) band else LadderForScope.AUTO
}

/**
 * The next episode to watch: the first playable, unwatched episode in
 * season/episode order. When every episode is watched, the first
 * playable episode (a re-watch from the start). Null when nothing in
 * the work can play. [season] narrows the search to one season (the
 * season screen's Play Season); null searches the whole work.
 */
fun nextUnwatchedEpisode(
    layout: ReleaseLayout?,
    progress: Map<Pair<Int, Int>, EpisodeProgress>,
    season: Int? = null,
): Pair<Int, Int>? {
    if (layout == null) return null
    val seasons = if (season != null) {
        layout.seasons.filter { it.number == season }
    } else {
        layout.seasons
    }
    var firstPlayable: Pair<Int, Int>? = null
    for (seasonGroup in seasons) {
        for (episode in seasonGroup.episodes) {
            val playable = episode.prints.any { it.playableHere || it.opensProviderPage }
            if (!playable) continue
            val scope = seasonGroup.number to episode.numberWithinSeason
            if (firstPlayable == null) firstPlayable = scope
            if (progress[scope]?.watched != true) return scope
        }
    }
    return firstPlayable
}

/**
 * SN-2 (Dec 2026): the season screen's Play Season label — it names
 * the episode the tap will play, in the detail page's own "S1:E3"
 * shape, plus the quality when one is named. "Play S1:E3 · 1080p",
 * "Play S1:E3" with no band, plain "Play Season" when nothing in
 * the season can play (no next episode to name). Pure, so a test
 * pins the wording without constructing the ViewModel.
 */
internal fun seasonPlayLabelFor(next: Pair<Int, Int>?, band: String?): String {
    if (next == null) return "Play Season"
    val episode = "S${next.first}:E${next.second}"
    return if (band != null) "Play $episode · $band" else "Play $episode"
}

/**
 * The free-space verdict for a device-file download. The file needs its
 * own size plus a 500 MB floor; when the size is unknown, only the
 * floor is required. The check is the gate — the message names the
 * file's size (or the floor), never the floor-adjusted total.
 */
const val DOWNLOAD_SPACE_FLOOR_BYTES: Long = 500L * 1024L * 1024L

sealed interface FreeSpaceVerdict {
    data object Ok : FreeSpaceVerdict
    data class NotEnough(val neededBytes: Long, val freeBytes: Long) : FreeSpaceVerdict
}

fun freeSpaceVerdictFor(freeBytes: Long, sizeBytes: Long?): FreeSpaceVerdict {
    val size = sizeBytes?.takeIf { it > 0 }
    val required = (size ?: 0L) + DOWNLOAD_SPACE_FLOOR_BYTES
    if (freeBytes >= required) return FreeSpaceVerdict.Ok
    return FreeSpaceVerdict.NotEnough(size ?: DOWNLOAD_SPACE_FLOOR_BYTES, freeBytes)
}

/** "Not enough space. This needs 1.2 GB, you have 800 MB free." — plain words, real numbers. */
fun notEnoughSpaceMessage(neededBytes: Long, freeBytes: Long): String =
    "Not enough space. This needs ${QualityOption.formatBytes(neededBytes)}, you have ${QualityOption.formatBytes(freeBytes)} free."

// ── DT-1 (round 2): determinate progress on the Play button ──

/**
 * DT-1 (Nov 2026, round 2): the Play button is the progress surface —
 * a determinate arc inside the jade pill tied to the resolve's real
 * pipeline stages, so the button itself shows how far the tap has got
 * instead of swapping its label to "Starting…". The fractions are
 * STAGE fractions, not a timer: a stage's fraction is only published
 * after that stage actually completed, so the arc can never run ahead
 * of the work or fake progress the resolver cannot report. The one
 * slow stage is the server bundle call; the local staging before it
 * and the player handoff after it are near-instant, so the arc moves
 * 0.20 → 0.55 → 0.85 and clears on navigation. Pure, so the mapping
 * pins here without a ViewModel.
 */
enum class PlayResolveStage {
    /** Tap accepted; local staging (failover / ladder / sync scope) done. */
    PREPARING,
    /** The server bundle call is in flight — the slow stage. */
    FINDING_COPY,
    /** Bundle received and staged; the player handoff is next. */
    STARTING_PLAYBACK,
}

/** The determinate fraction a stage publishes — strictly increasing, never 0 or 1. */
fun playResolveProgress(stage: PlayResolveStage): Float = when (stage) {
    PlayResolveStage.PREPARING -> 0.20f
    PlayResolveStage.FINDING_COPY -> 0.55f
    PlayResolveStage.STARTING_PLAYBACK -> 0.85f
}

/** The stage's plain-words label, painted on the Play button while it resolves. */
fun playResolveStageLabel(stage: PlayResolveStage): String = when (stage) {
    PlayResolveStage.PREPARING -> "Preparing…"
    PlayResolveStage.FINDING_COPY -> "Finding the best copy…"
    PlayResolveStage.STARTING_PLAYBACK -> "Starting playback…"
}

// ── DT-3 (round 2): the episode row's current season ──

/**
 * DT-3 (Nov 2026, round 2): which season the Detail page's episode
 * row shows — the season of the next episode to watch, else the resume
 * season, else the first season on the page. A season the layout does
 * not carry is never returned. Pure, so the default pins here.
 */
fun defaultEpisodeRowSeason(
    layout: ReleaseLayout?,
    progress: Map<Pair<Int, Int>, EpisodeProgress>,
    resume: ResumePoint?,
): Int? {
    if (layout == null) return null
    val numbers = layout.seasons.map { it.number }
    if (numbers.isEmpty()) return null
    val next = nextUnwatchedEpisode(layout, progress)?.first
    if (next != null && next in numbers) return next
    val resumed = resume?.season?.takeIf { it in numbers }
    if (resumed != null) return resumed
    return numbers.first()
}

// ── Inline download progress (Dec 2026, spacious progress lane) ──

/**
 * Spacious progress lane (7 Dec 2026): the active download for one
 * title, as the Detail screen paints it — the same ledger row the
 * Downloads screen reads, projected down to what the page needs:
 * the rung's label, the real bytes / percent / state, the viewer
 * failure reason, and whether it stalled. Nothing here is invented:
 * every field comes straight off a [DeviceDownload], so the button
 * morph, the inline row and the sheet rung can never disagree with
 * the Downloads row about the same download.
 */
data class DetailDownloadProgress(
    val id: String,
    val handle: String,
    val label: String,
    val state: DeviceDownloadState,
    /** Null while the total is unknown — the bar reads indeterminate, never a guessed share. */
    val progress: Float?,
    val percent: Int?,
    val bytesDownloaded: Long,
    val bytesTotal: Long,
    /** The viewer-mapped failure reason — null unless the row failed or stalled short. */
    val failureReason: String?,
    val stalled: Boolean,
)

/** The ledger row as the Detail page paints it. */
fun detailDownloadProgressFor(row: DeviceDownload): DetailDownloadProgress =
    DetailDownloadProgress(
        id = row.id,
        handle = row.handle,
        label = row.printLabel.ifBlank { row.title },
        state = row.state,
        progress = row.progress.takeIf { row.bytesTotal > 0 },
        percent = row.percent,
        bytesDownloaded = row.bytesDownloaded,
        bytesTotal = row.bytesTotal,
        failureReason = row.failureReason,
        stalled = row.stalled,
    )

/**
 * The one download the Detail page tracks for this title: the
 * highest-priority live row among this title's handles — a moving
 * download first, then a queued one, then a paused one, then a
 * partial or failed one. A tie inside one tier takes the ledger's
 * own order (newest first). A READY row never answers: a landed file
 * is the Download button's own "✓ Downloaded" state, not a progress
 * row — so this returns null when the title's only row already
 * landed, and the button plays it. Null when no handle matches at
 * all, so a title with no download shows no progress UI whatsoever.
 */
fun activeDownloadForTitle(
    rows: List<DeviceDownload>,
    handles: Set<String>,
): DetailDownloadProgress? {
    if (handles.isEmpty()) return null
    val rank = mapOf(
        DeviceDownloadState.DOWNLOADING to 0,
        DeviceDownloadState.QUEUED to 1,
        DeviceDownloadState.PAUSED to 2,
        DeviceDownloadState.PARTIAL to 3,
        DeviceDownloadState.FAILED to 4,
    )
    return rows
        .filter { it.handle.isNotBlank() && it.handle in handles }
        .minByOrNull { rank[it.state] ?: Int.MAX_VALUE }
        ?.takeIf { it.state in rank }
        ?.let { detailDownloadProgressFor(it) }
}

/**
 * The same ledger rows keyed by handle, for the quality sheet's
 * per-rung rows — one entry per handle this title owns. Unlike
 * [activeDownloadForTitle] a READY row rides along here: a rung
 * already on the device shows its check in the sheet.
 */
fun downloadProgressByHandleFor(
    rows: List<DeviceDownload>,
    handles: Set<String>,
): Map<String, DetailDownloadProgress> {
    if (handles.isEmpty()) return emptyMap()
    val out = LinkedHashMap<String, DetailDownloadProgress>()
    for (row in rows) {
        if (row.handle.isBlank() || row.handle !in handles) continue
        out.putIfAbsent(row.handle, detailDownloadProgressFor(row))
    }
    return out
}

/** What one tap on the active download does. */
enum class DetailDownloadAction {
    /** A moving download — the tap pauses it. */
    PAUSE,
    /** A paused download — the tap resumes it. */
    RESUME,
    /** A failed or partial download — the tap retries it. */
    RETRY,
    /** A landed file with a local URI — the tap plays it. */
    PLAY_LOCAL,
    /** Nothing to do — the tap falls through to the sheet. */
    NONE,
}

/**
 * The Download button's tap, once a download exists for this title —
 * the same decision the inline row's action button reads, so the two
 * can never disagree. A QUEUED row pauses like a moving one (the
 * repository accepts a pause on QUEUED); a READY row plays only when
 * a local URI exists to play, otherwise the tap falls through to the
 * sheet like any no-download tap.
 */
fun detailDownloadActionFor(
    progress: DetailDownloadProgress?,
    hasLocalUri: Boolean,
): DetailDownloadAction {
    if (progress == null) return DetailDownloadAction.NONE
    return when (progress.state) {
        DeviceDownloadState.DOWNLOADING,
        DeviceDownloadState.QUEUED -> DetailDownloadAction.PAUSE
        DeviceDownloadState.PAUSED -> DetailDownloadAction.RESUME
        DeviceDownloadState.FAILED,
        DeviceDownloadState.PARTIAL -> DetailDownloadAction.RETRY
        DeviceDownloadState.READY ->
            if (hasLocalUri) DetailDownloadAction.PLAY_LOCAL else DetailDownloadAction.NONE
    }
}

/** The state word the inline row and the sheet rung paint. */
fun detailDownloadStateLabel(progress: DetailDownloadProgress): String = when (progress.state) {
    DeviceDownloadState.DOWNLOADING -> "Downloading"
    DeviceDownloadState.QUEUED -> "Queued"
    DeviceDownloadState.PAUSED -> "Paused"
    DeviceDownloadState.FAILED -> "Download failed"
    DeviceDownloadState.PARTIAL -> "Partially saved"
    DeviceDownloadState.READY -> "Downloaded"
}

/**
 * The morphing Download button's short text for one progress state —
 * the percent while it moves (or "Downloading" while the total is
 * still unknown), "Queued" / "Paused" while it waits, "Retry" for a
 * stopped one, "Downloaded" once it lands. Never a label for a state
 * the row cannot be in.
 */
fun downloadMorphTextFor(progress: DetailDownloadProgress): String = when (progress.state) {
    DeviceDownloadState.DOWNLOADING -> progress.percent?.let { "$it%" } ?: "Downloading"
    DeviceDownloadState.QUEUED -> "Queued"
    DeviceDownloadState.PAUSED -> "Paused"
    DeviceDownloadState.FAILED,
    DeviceDownloadState.PARTIAL -> "Retry"
    DeviceDownloadState.READY -> "Downloaded"
}

/**
 * The morphing Download button's spoken name — the rung, the real
 * percent and what the tap does, so TalkBack hears the state the
 * sighted button shows. The idle button keeps its own label; this
 * only ever describes a morph state.
 */
fun downloadMorphDescriptionFor(progress: DetailDownloadProgress): String {
    val percent = progress.percent?.let { ", $it percent" }.orEmpty()
    return when (detailDownloadActionFor(progress, hasLocalUri = true)) {
        DetailDownloadAction.PAUSE -> "Downloading ${progress.label}$percent. Tap to pause."
        DetailDownloadAction.RESUME -> "Paused ${progress.label}$percent. Tap to resume."
        DetailDownloadAction.RETRY -> "Download of ${progress.label} stopped$percent. Tap to retry."
        DetailDownloadAction.PLAY_LOCAL -> "Downloaded ${progress.label}. Tap to play."
        DetailDownloadAction.NONE -> "Download ${progress.label}."
    }
}

/**
 * The minimum gap between published progress updates — the streaming
 * UX standard (~0.1 s) so the UI never thrashes on chunk ticks. The
 * ledger itself ticks about every 250 ms, so this is a guard against
 * faster bursts, not the usual pace: a percent that changes inside
 * the gap waits for the next tick instead of forcing a frame.
 */
const val DOWNLOAD_PROGRESS_THROTTLE_MS: Long = 100L

/**
 * Whether a fresh per-title progress candidate should reach the UI.
 * Presence changes, row changes and state changes always publish —
 * a download starting, stopping or landing must never wait out a
 * throttle. A percent-only change publishes only once the throttle
 * gap has passed since the last publish; anything else (bytes moving
 * inside one percent, a repeated tick) stays quiet until the next
 * candidate that does qualify — except a total-less download, whose
 * percent is always null: bytes moving is its only progress signal,
 * so it publishes on the same throttle. Pure, so the throttle pins
 * in tests.
 */
fun shouldPublishDownloadProgress(
    last: DetailDownloadProgress?,
    candidate: DetailDownloadProgress?,
    lastPublishMs: Long,
    nowMs: Long,
): Boolean {
    if (last == null && candidate == null) return false
    if ((last == null) != (candidate == null)) return true
    val prev = last!!
    val next = candidate!!
    if (prev.id != next.id) return true
    if (prev.state != next.state) return true
    if (prev.stalled != next.stalled) return true
    if (prev.failureReason != next.failureReason) return true
    if (prev.percent != next.percent) {
        return nowMs - lastPublishMs >= DOWNLOAD_PROGRESS_THROTTLE_MS
    }
    // 9 Dec 2026 (unknown-size completion, G6): a download with no total
    // has no percent at all — null from the first byte to the last — so
    // the percent branch above can never fire for it, and the Detail row
    // would freeze at the first bytes value for the whole download.
    // Bytes moving IS the progress signal here: publish it on the same
    // throttle as a percent tick. Unchanged bytes still stay quiet.
    if (next.percent == null && prev.bytesDownloaded != next.bytesDownloaded) {
        return nowMs - lastPublishMs >= DOWNLOAD_PROGRESS_THROTTLE_MS
    }
    return false
}
