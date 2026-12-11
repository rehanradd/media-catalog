package com.raddstream.app.player
import androidx.media3.common.PlaybackException
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.HttpDataSource
import com.raddstream.app.network.models.Playability

/** The HTTP status our own redirector answers when the quality gate refuses a rung. */
const val GATE_REFUSED_HTTP_STATUS: Int = 402

/**
 * Salaar (2026-11-12): did this player error come from OUR redirector refusing the
 * rung — the quality gate's 402 — rather than from a copy that merely failed?
 * Media3 1.3.1 (the pinned version) carries the status in the exception two ways:
 * the message of [HttpDataSource.InvalidResponseCodeException] is exactly
 * "Response code: 402", and the cause chain holds the exception itself. Either
 * signal is enough; a 404/403 is NOT a refusal (that handle may be dead while its
 * same-rung runner-ups are fine), and any other code is not a gate at all.
 */
internal fun isGateRefusalError(error: PlaybackException): Boolean {
    if (error.errorCode == PlaybackException.ERROR_CODE_IO_BAD_HTTP_STATUS &&
        error.message?.contains("Response code: $GATE_REFUSED_HTTP_STATUS") == true
    ) return true
    var cause: Throwable? = error.cause
    while (cause != null) {
        if (cause is HttpDataSource.InvalidResponseCodeException &&
            cause.responseCode == GATE_REFUSED_HTTP_STATUS
        ) return true
        cause = cause.cause
    }
    return false
}

/**
 * Session 158 (S5): did this player error come from OUR redirector
 * answering that the handle has no playable source — a 404, 403 or 410
 * — rather than from a copy that merely failed? The same two signals
 * Media3 1.3.1 carries for the gate refusal (see [isGateRefusalError]):
 * the message of [HttpDataSource.InvalidResponseCodeException] is
 * exactly "Response code: 404", and the cause chain holds the exception
 * itself. A dead handle will not heal on a second try of the SAME
 * address — the next move is a different handle, never RetrySame. The
 * 403 joins the set because the redirector answers it for a handle whose
 * source is gone, the same dead class the cache engine files 403 under.
 */
internal fun isDeadHandleError(error: PlaybackException): Boolean {
    if (error.errorCode == PlaybackException.ERROR_CODE_IO_BAD_HTTP_STATUS &&
        (error.message?.contains("Response code: 404") == true ||
            error.message?.contains("Response code: 403") == true ||
            error.message?.contains("Response code: 410") == true)
    ) return true
    var cause: Throwable? = error.cause
    while (cause != null) {
        if (cause is HttpDataSource.InvalidResponseCodeException &&
            (cause.responseCode == 404 || cause.responseCode == 403 || cause.responseCode == 410)
        ) return true
        cause = cause.cause
    }
    return false
}

/**
 * 9 Dec 2026 (re-mint, G2): did this player error come from a handle whose
 * signed mint expired — a 403 or 410 — rather than from a handle that never
 * existed? The set is [isDeadHandleError]'s minus 404: a 404 says "no playable
 * source for that handle", a mint that was never there; a 403/410 on a handle
 * that already played says the mint's window closed under playback. The caller
 * pairs this with "after the first frame" so a 403/410 that never played stays
 * a dead handle (hop), while one that played becomes a re-mint candidate.
 * Same two signals Media3 carries the status in (see [isGateRefusalError]).
 */
internal fun isExpiredHandleError(error: PlaybackException): Boolean {
    if (error.errorCode == PlaybackException.ERROR_CODE_IO_BAD_HTTP_STATUS &&
        (error.message?.contains("Response code: 403") == true ||
            error.message?.contains("Response code: 410") == true)
    ) return true
    var cause: Throwable? = error.cause
    while (cause != null) {
        if (cause is HttpDataSource.InvalidResponseCodeException &&
            (cause.responseCode == 403 || cause.responseCode == 410)
        ) return true
        cause = cause.cause
    }
    return false
}

/** The HTTP status our own redirector answers when the per-IP play bucket is full. */
const val RATE_LIMITED_HTTP_STATUS: Int = 429

/**
 * Batch C (2026-11-14, 429-storm audit), refined 11 Dec 2026 (Inception,
 * build 3395): did this player error come from OUR redirector answering
 * 429 — the per-IP play bucket (30/min) is full — rather than from a
 * copy that merely failed? Two signals, and they are no longer equal:
 *
 * - The cause chain is AUTHORITATIVE when it holds an
 *   [HttpDataSource.InvalidResponseCodeException]: our own redirector
 *   always answers its 429 with a `Retry-After` header (viewer.py
 *   `_public_gate`, and §16.5 of the server spec), while an upstream
 *   host's 429 — the file's own CDN refusing after our 302 — carries
 *   none. So a 429 WITH `Retry-After` is our bucket (stop), and a 429
 *   WITHOUT it is the file's host (hop, see [isUpstreamRateLimitedError]).
 * - The message half — a bare "Response code: 429" with no exception
 *   to inspect — still counts as our bucket: with nothing to prove the
 *   429 upstream, fail safe toward "stop" (Batch C).
 *
 * Before this fix every 429 stopped the player at once, so a single
 * dead upstream file (Inception 1080p: hakunaymatata 429, no
 * Retry-After) black-screened the player and never tried the 720p
 * rung. A 429 is NOT a dead handle and NOT a gate refusal ONLY when
 * it is ours: the bucket is per IP, not per rung, so hopping only
 * re-presses the same refused bucket. The only honest move for OURS
 * is to stop pressing and hand the viewer the choice.
 */
@UnstableApi
internal fun isRateLimitedError(error: PlaybackException): Boolean {
    var cause: Throwable? = error.cause
    while (cause != null) {
        if (cause is HttpDataSource.InvalidResponseCodeException &&
            cause.responseCode == RATE_LIMITED_HTTP_STATUS
        ) {
            // Chain half: our bucket's 429 always carries Retry-After;
            // an upstream 429 after the 302 carries none.
            return hasRetryAfterHeader(cause)
        }
        cause = cause.cause
    }
    // Message half: no chain to inspect, so nothing can prove the 429
    // is upstream — fail safe toward "stop" (Batch C).
    return error.errorCode == PlaybackException.ERROR_CODE_IO_BAD_HTTP_STATUS &&
        error.message?.contains("Response code: $RATE_LIMITED_HTTP_STATUS") == true
}

/**
 * Inception (11 Dec 2026, build 3395): did this player error come from
 * the file's OWN host answering 429 after our redirector's 302 — the
 * host refusing this file — rather than from our play bucket? The
 * response carries no `Retry-After`, which our redirector always sends
 * on its own 429 (§16.5). The host is refusing this file, so the move
 * is a hop to another copy — never a pause. A bare message-only 429
 * (no chain) is NOT upstream: with nothing to inspect, fail safe
 * toward our bucket (see [isRateLimitedError]).
 */
@UnstableApi
internal fun isUpstreamRateLimitedError(error: PlaybackException): Boolean {
    var cause: Throwable? = error.cause
    while (cause != null) {
        if (cause is HttpDataSource.InvalidResponseCodeException &&
            cause.responseCode == RATE_LIMITED_HTTP_STATUS
        ) {
            return !hasRetryAfterHeader(cause)
        }
        cause = cause.cause
    }
    return false
}

/**
 * True when this response carries a `Retry-After` header (any casing).
 *
 * Revyl 3407 (11 Dec 2026): [HttpURLConnection.getHeaderFields] stores
 * the HTTP status line under a NULL key, and Media3 passes that map
 * through untouched — so reading the status-line entry threw NPE and
 * killed the app process inside `onPlayerError` before any failover or
 * Retry dialog could show. Compare from the literal (null safe) and
 * treat a null map as "no Retry-After". The key is read as `entry.key`,
 * never destructured: Kotlin's `(name, _)` destructure null-checks the
 * component, so it throws `component1(...) must not be null` on the
 * status-line entry (CI run 48715038981 proved it) — the destructure
 * IS the crash, not the equals call.
 */
@UnstableApi
private fun hasRetryAfterHeader(
    cause: HttpDataSource.InvalidResponseCodeException,
): Boolean = cause.headerFields?.any { entry ->
    "Retry-After".equals(entry.key, ignoreCase = true)
} ?: false

/**
 * Pure failover policy for a [PlayBundle], implementing API_V2.md §5:
 * "Try rank 1; on error, retry once, then move to rank 2, then rank 3 — never beyond
 * max_ranks (each failover is reported back)."
 *
 * Deliberately Android-free so it is JVM-unit-testable; `PlaybackService` drives it with real
 * player errors and `PlayerSessionStore` carries the visible outcome (which print settled and
 * why each previous candidate died) to the overlay UI.
 */

/** One entry of the auditable failover trail (shown in the UI + future telemetry POST). */
data class FailoverRecord(
    val rank: Int,
    val releaseId: Int,
    val label: String,
    /** Short human reason, e.g. "HTTP 404", "Decoder failed at 00:12", "link expired". */
    val reason: String,
    /** What the player did about it: "retried", "skipped to next rank", "skipped (keep-only)". */
    val action: String,
)

/**
 * Why the player stopped and needs someone else. There is no WebView member because a page never
 * reaches the player: [com.raddstream.app.viewmodel.DetailViewModel] opens the provider-page screen
 * for it before playback starts. Inside a failover bundle, then, [DOWNLOAD_ONLY] and
 * [NO_CANDIDATE_LEFT] are the only honest exits — a link that cannot play here is kept, and says so.
 * [START_TIMEOUT] is the third: no candidate failed, but none produced a frame within the start
 * deadline, so the player stops waiting and hands the viewer the choice.
 */
enum class HandoffWhy {
    DOWNLOAD_ONLY,
    NO_CANDIDATE_LEFT,
    START_TIMEOUT,
    /**
     * NAV-4 (Session 126): the shared link itself rotted — a signed handle whose
     * window closed, or a bundle the server says is stale. The give-up card must
     * say exactly that ("this shared link has expired"), not the generic "nothing
     * playable", because the fix is a fresh link, not another print.
     */
    EXPIRED_LINK,
    /**
     * Salaar (2026-11-12): the server refused every rung it was handed with the
     * quality gate's 402 — the best quality is VIP-only and no free rung was left
     * to step down to. The give-up card must say that plainly ("this quality
     * needs VIP"), not the generic "nothing playable", because the fix is a lower
     * quality or VIP, not another retry of the same rung.
     */
    GATE_REFUSED,
    /**
     * Batch C (2026-11-14, 429-storm audit): the server's per-IP play bucket
     * (30/min) is full and answered 429. The bucket is per IP, not per rung,
     * so every hop or rank step re-presses the same refused bucket — the
     * machine stops at once and hands off. The give-up card must say the
     * server asked the app to wait, not the generic "nothing playable",
     * because the fix is a moment's wait and a user-gated retry, never an
     * automatic re-press (Media3's exception carries no Retry-After to honour).
     */
    RATE_LIMITED,
    /**
     * Mid-play stall watchdog (9 Dec 2026): the playhead made no progress
     * for thirty seconds on every copy the watchdog tried — three
     * consecutive watchdog failovers with no advance between them — so the
     * session stops hopping and hands the viewer the choice. The give-up
     * card must say playback stalled, not the generic "nothing playable",
     * because the fix is a different copy or a retry, not another print.
     */
    STALLED,
}

sealed class FailoverDecision {
    /** Keep the same rendition, prepare again after [backoffMs] (policy.retry_same). */
    data class RetrySame(val index: Int, val backoffMs: Long, val record: FailoverRecord) : FailoverDecision()

    /**
     * 9 Dec 2026 (re-mint, G2): re-press the SAME rendition after [backoffMs] —
     * the same handle on our own redirector, which mints a fresh upstream URL
     * per request — and resume from the saved position. Mechanically a reload
     * of the same rendition, like [RetrySame], but semantically different: a
     * retry re-presses a load that failed, a re-mint re-presses a mint that
     * expired. Capped at [FailoverStateMachine.MAX_REMINT_ATTEMPTS] per
     * rendition per play session, with doubling backoff, so a dead handle
     * cannot spin forever; past the cap the machine hands off as EXPIRED_LINK.
     */
    data class ReMint(val index: Int, val backoffMs: Long, val record: FailoverRecord) : FailoverDecision()

    /**
     * MX idea #1 (2026-11-18): a decode failure is a decoder problem, not a dead copy.
     * Retry the SAME rendition once with the software (FFmpeg) decoder before hopping
     * to another copy. The service reloads the same rendition at the same position;
     * the player was built with EXTENSION_RENDERER_MODE_PREFER, so the fresh prepare
     * re-runs renderer selection with the FFmpeg audio renderer first. (It claims
     * AAC and the other common formats too, not only AC-3/E-AC-3/DTS/TrueHD/MLP —
     * see the MX #1 comment at PlaybackService.buildPlayer.) One per rendition: a
     * second decode failure falls through to the ordinary hop path. No backoff —
     * the decoder is the problem, not the network, so waiting buys nothing.
     */
    data class RetryWithSoftwareDecoder(val index: Int, val record: FailoverRecord) : FailoverDecision()

    /**
     * MX idea #3 (2026-11-19): a decode failure is a decoder problem, not a dead copy —
     * and the #1 audio retry above is either spent or unavailable. Retry the SAME
     * rendition once with the OTHER video decoder ([targetMode]: hardware ↔ software
     * MediaCodec) before hopping to another copy. The service rebuilds the player in
     * the other mode and reloads the same rendition at the same position; it also
     * tells the viewer, in plain words, that the decoder switched. One per
     * rendition: a second decode failure falls through to the ordinary hop path.
     * It does not touch the retry_same budget: a decoder retry and a network retry
     * are different kinds of second chance. The fallback is ephemeral — it updates
     * the effective mode in the store, never the viewer's persisted preference.
     */
    data class RetryWithOtherDecoderMode(
        val index: Int,
        val targetMode: DecoderMode,
        val record: FailoverRecord,
    ) : FailoverDecision()

    /**
     * Switch to another copy of the SAME rung, [streamId], at [playUrl] (our own
     * redirector, one handle swapped for another). Silent by contract: same quality,
     * same position, no banner, no dialog — the viewer keeps watching while a
     * different server answers. [backoffMs] is the wait before the hop loads
     * (3 Dec 2026, inventory 1-5): hops used to fire at once, ~1/sec, until the
     * server's per-minute bucket 429'd the session — the wait grows per hop.
     */
    data class AdvanceBackup(
        val index: Int,
        val streamId: String,
        val playUrl: String,
        val record: FailoverRecord,
        val backoffMs: Long = 0L,
    ) : FailoverDecision()

    /**
     * Switch to rendition [index]; [settledLabel] is what the top-bar chip must show.
     * [backoffMs] is the wait before the step loads (3 Dec 2026, inventory 1-5):
     * the same growing wait as [AdvanceBackup], so a rank step never re-presses
     * the redirector at once either.
     */
    data class Advance(
        val index: Int,
        val settledLabel: String,
        val record: FailoverRecord,
        val backoffMs: Long = 0L,
    ) : FailoverDecision()

    /** Nothing else the native player can try — surface [why] to the user. */
    data class Handoff(val why: HandoffWhy, val detail: String?, val record: FailoverRecord?) : FailoverDecision()
}

/**
 * Session 121 (P-6): human words for a raw player error summary. `PlaybackService.summarize`
 * returns ExoPlayer's `errorCodeName` plus the exception's first line — e.g.
 * "ERROR_CODE_IO_NETWORK_CONNECTION_TIMEOUT ..." — which the give-up card used to print
 * verbatim, wrapped mid-word. A viewer cannot act on a constant name, so the machine
 * translates the known codes into sentences and the raw text never reaches a
 * user-visible surface. Anything without an `ERROR_CODE_` token is already human
 * ("link expired before load", "Reached max_ranks=…") and passes through untouched, so
 * this is idempotent. The raw code is still written to logcat by `PlaybackService`
 * before it calls `onFailure`, so diagnosis loses nothing.
 *
 * PL-17 (7 Dec 2026): the pass-through had a hole — a wire payload is not
 * human text. The `/api/v2/play` 409 problem body
 * (`{"success": false, "error": "no_playable_source", "message": "That copy
 * didn't play. Try another quality."}`) reached the give-up card verbatim
 * through this branch. A JSON-shaped payload is translated here instead:
 * the embedded human `message` when it has one, the `error` code's
 * sentence when it does not, and the generic sentence when it has neither.
 * The same rule covers a bare error-code token. No raw JSON ever reaches
 * a user-visible surface again; the funnel is the single place that
 * decides, so `friendlyNetworkError` (the Throwable mapper) is not the
 * route here — this funnel works on strings, and it now speaks both.
 */
internal fun humanizeErrorSummary(raw: String): String {
    val trimmed = raw.trim()
    if (trimmed.startsWith("{") || JSON_ERROR_BODY.matches(trimmed)) {
        // A wire payload, not a sentence: translate it, never print it.
        jsonErrorMessage(trimmed)?.let { return it }
        jsonErrorCode(trimmed)?.let { return errorCodeSentence(it) }
        return "Playback failed. Retry, or try another version."
    }
    if (!raw.contains("ERROR_CODE_")) return raw
    return when {
        raw.contains("ERROR_CODE_IO_NETWORK_CONNECTION_TIMEOUT") ->
            "The connection timed out. Check your connection and try again."
        raw.contains("ERROR_CODE_IO_NETWORK_CONNECTION_FAILED") ->
            "Could not reach the server. Check your connection and try again."
        raw.contains("ERROR_CODE_IO_INVALID_HTTP_CONTENT_TYPE") ->
            "The server sent something that is not a video."
        // Batch C (2026-11-14, 429-storm audit): a 429 is the server asking
        // the app to wait, not a dead link — say so, in the card's own words.
        // It must sit above the generic BAD_HTTP_STATUS branch below it.
        raw.contains("Response code: 429") ->
            "The server asked us to slow down. Wait a moment, then retry."
        raw.contains("ERROR_CODE_IO_BAD_HTTP_STATUS") ->
            "The server refused this link."
        raw.contains("ERROR_CODE_IO_FILE_NOT_FOUND") ->
            "This copy is no longer on the server."
        raw.contains("ERROR_CODE_IO_NO_PERMISSION") ->
            "The server refused access to this copy."
        // MX idea #1 (2026-11-18): a decode failure is the exact error the
        // software decoder exists to fix — it must read as a device problem,
        // not the generic "playback failed". (The ERROR_CODE_DECODER branch
        // below does not match it: "DECODING_FAILED" holds no "DECODER"
        // substring, so without this branch it fell to the generic message.)
        raw.contains("ERROR_CODE_DECODING_FAILED") ->
            "This device could not play this video."
        raw.contains("ERROR_CODE_DECODER") ->
            "This device could not play this video."
        raw.contains("ERROR_CODE_IO_") ->
            "The video could not be loaded. Check your connection and try again."
        else -> "Playback failed. Retry, or try another version."
    }
}

/** PL-17: the `message` field of a JSON error body, unescaped — null when it is not human. */
private fun jsonErrorMessage(payload: String): String? {
    val match = JSON_MESSAGE_FIELD.find(payload) ?: return null
    val text = match.groupValues[1]
        .replace("\\\"", "\"")
        .replace("\\\\", "\\")
        .trim()
    // A message that is itself wire data (another object, a code) is not
    // human copy — fall through to the code mapping instead of printing it.
    if (text.isEmpty() || text.startsWith("{") || text.startsWith("\"")) return null
    return text
}

/** PL-17: the `error` field of a JSON error body, or the payload itself when it is a bare code. */
private fun jsonErrorCode(payload: String): String? =
    JSON_ERROR_FIELD.find(payload)?.groupValues?.get(1)
        ?: payload.trim().takeIf { JSON_ERROR_BODY.matches(it) }

/** PL-17: the sentence for one API `error` code. Unknown codes fall through to the generic. */
private fun errorCodeSentence(code: String): String = when (code) {
    "no_playable_source" -> "That copy didn't play. Try another quality."
    "rate_limited", "rate_limit" -> "The server asked us to slow down. Wait a moment, then retry."
    "not_found" -> "This copy is no longer on the server."
    "expired", "expired_link" -> "That link has expired — fetch a fresh one."
    else -> "Playback failed. Retry, or try another version."
}

private val JSON_MESSAGE_FIELD = Regex("\"message\"\\s*:\\s*\"((?:[^\"\\\\]|\\\\.)*)\"")
private val JSON_ERROR_FIELD = Regex("\"error\"\\s*:\\s*\"([^\"]+)\"")
private val JSON_ERROR_BODY = Regex("""[a-z][a-z0-9_]*""")

/**
 * H4 R7: the failure class for a mid-playback report, or null when nothing should be reported.
 *
 * The server can never see a segment fetch (the 302 hands the player straight to the host), so
 * the only way it learns a link died mid-play is the app telling it. The report fires when the
 * machine ABANDONS the rendition — [FailoverDecision.Advance], [FailoverDecision.AdvanceBackup]
 * or [FailoverDecision.Handoff] — because the abandoned copy really did die, whether or not the
 * hop that follows succeeds. It does NOT fire on [FailoverDecision.RetrySame], [FailoverDecision.ReMint] or the two decoder
 * retries: the rendition gets another chance there, and reporting it dead would be false.
 *
 * The class names the failure for the server, which decides what strikes: only `dead_handle` —
 * a 404/403/410 from OUR redirector — writes the negative cache. `network` is the default for
 * an unclassified mid-play load error (transport, never a strike), `decode` is a decoder problem,
 * `gate` and `rate_limited` are our own decisions. An [FailoverDecision.Handoff] for an expired
 * link reports nothing: the token rotted, not the source — the next press re-resolves for a fresh
 * token, and a 12-hour negative-cache strike would wrongly bury a live source.
 */
internal fun midPlaybackReportClass(
    decision: FailoverDecision,
    isDeadHandle: Boolean = false,
    isGateRefusal: Boolean = false,
    isRateLimited: Boolean = false,
    isDecodingFailed: Boolean = false,
): String? {
    val abandons = decision is FailoverDecision.Advance ||
        decision is FailoverDecision.AdvanceBackup ||
        decision is FailoverDecision.Handoff
    if (!abandons) return null
    if (decision is FailoverDecision.Handoff && decision.why == HandoffWhy.EXPIRED_LINK) return null
    return when {
        isDeadHandle -> "dead_handle"
        isGateRefusal -> "gate"
        isRateLimited -> "rate_limited"
        isDecodingFailed -> "decode"
        else -> "network"
    }
}

class FailoverStateMachine(
    private val renditions: List<PlaybackRendition>,
    private val policy: PlaybackFailurePolicy,
) {

    companion object {
        /**
         * Cap on one hop's wait (3 Dec 2026, inventory 1-5): a hop must never
         * wait so long the 50 s start watchdog fires first. 6.4 s is the
         * fourth doubling of the 800 ms policy backoff.
         */
        const val MAX_HOP_BACKOFF_MS: Long = 6_400L

        /**
         * 9 Dec 2026 (re-mint, G2): how many times one rendition may be
         * re-minted in one play session before the machine admits the handle
         * is genuinely dead and hands off as EXPIRED_LINK. Three re-mints
         * cover a mint that expires mid-movie and a slow re-resolve; a fourth
         * failure is the handle, not the clock.
         */
        const val MAX_REMINT_ATTEMPTS: Int = 3
    }

    private val attemptsByIndex = HashMap<Int, Int>()
    private val backupsUsedByIndex = HashMap<Int, Int>()
    /** 9 Dec 2026 (re-mint, G2): re-mints spent per rendition in this session. */
    private val reMintAttemptsByIndex = HashMap<Int, Int>()
    /** Renditions whose one software-decoder retry is already spent (MX idea #1). */
    private val softwareRetryUsedByIndex = HashSet<Int>()
    /** Renditions whose one other-decoder-mode retry is already spent (MX idea #3). */
    private val modeFallbackUsedByIndex = HashSet<Int>()
    private var ranksBurned = 0
    /**
     * 3 Dec 2026 (inventory 1-5): hops issued in this press. The wait before a
     * hop doubles per hop — the first waits the policy's backoff, the next twice
     * that, and so on — so a dead ladder re-presses at a slowing cadence instead
     * of ~1/sec until the server's per-minute bucket 429s the session.
     */
    private var hops = 0
    private val _log = ArrayList<FailoverRecord>()

    val log: List<FailoverRecord> get() = _log.toList()

    /**
     * The next silent runner-up of rung [index], as handle + address of ours, or null
     * when this rung has none left. A backup only ever replaces a URL on our own
     * redirector ([streamUrlForHandle]), so a hop can never aim the player at an
     * address the app was not given.
     *
     * 3 Dec 2026 (inventory 1-5): capped at [PlaybackFailurePolicy.maxBackupsPerRung]
     * per rung — a rung with seven backups used to burn the whole list in ~8 s on
     * one dead link. Past the cap the machine steps down a rank instead.
     */
    private fun nextBackupFor(index: Int): Pair<String, String>? {
        val rendition = renditions.getOrNull(index) ?: return null
        val used = backupsUsedByIndex[index] ?: 0
        if (used >= policy.maxBackupsPerRung) return null
        for (handle in rendition.playback.backupStreamIds.drop(used)) {
            val url = streamUrlForHandle(rendition.playback.playUrl, handle) ?: continue
            backupsUsedByIndex[index] = used + 1
            return handle to url
        }
        return null
    }

    /**
     * The wait before the next hop: the policy's backoff, doubling per hop in
     * this press, capped at [MAX_HOP_BACKOFF_MS]. The cap keeps a late hop
     * inside the 50 s start watchdog — a hop must never wait so long the
     * watchdog fires first. Hop 1 waits backoffMs, hop 2 twice that, and so on.
     */
    private fun nextHopBackoffMs(): Long {
        hops += 1
        val multiplier = 1L shl minOf(hops - 1, 4)
        return minOf(policy.backoffMs * multiplier, MAX_HOP_BACKOFF_MS)
    }

    /**
     * 9 Dec 2026 (re-mint, G2): the wait before re-mint attempt [usedSoFar]
     * (1-based) — the policy backoff, doubling per attempt, capped like a
     * hop so a re-mint never waits past the start watchdog.
     */
    private fun nextReMintBackoffMs(usedSoFar: Int): Long {
        val multiplier = 1L shl minOf(usedSoFar - 1, 4)
        return minOf(policy.backoffMs * multiplier, MAX_HOP_BACKOFF_MS)
    }

    /** Index chosen at bundle load time, or null when no candidate is directly playable. */
    var activeIndex: Int = -1
        private set

    /**
     * Directly playable = our own address can go to ExoPlayer today: a stream/both file or HLS
     * manifest, non-blank `play_url`. `download`, `none` and anything unclassified are NOT
     * playable in-player and are offered for keeping instead, with [NOT_PLAYABLE_HERE] on them.
     */
    private fun isPlayable(index: Int): Boolean {
        val r = renditions.getOrNull(index) ?: return false
        return !r.playback.playUrl.isNullOrBlank() &&
            r.playback.playabilityOrUnknown() in setOf(Playability.STREAM, Playability.BOTH)
    }

    /** Initial rendition selection. Records why skipped candidates were skipped. */
    fun selectInitial(): Int? {
        for (i in renditions.indices) {
            val r = renditions[i]
            if (isPlayable(i)) {
                activeIndex = i
                return i
            }
            _log.add(skipRecord(i, r))
        }
        activeIndex = -1
        return null
    }

    /**
     * Why a candidate was not chosen — in quality/behaviour words, never naming who hosts
     * anything. A keep-only link says the true thing: this app cannot present it.
     */
    private fun skipRecord(i: Int, r: PlaybackRendition): FailoverRecord {
        val why = when (r.playback.playabilityOrUnknown()) {
            Playability.DOWNLOAD -> NOT_PLAYABLE_HERE
            Playability.WEBVIEW, Playability.RESOLVE_REQUIRED ->
                "$NOT_PLAYABLE_HERE — only presents outside this app"
            Playability.NONE, Playability.UNKNOWN -> "no usable link on this rank"
            else -> if (r.playback.playUrl.isNullOrBlank()) "no address of ours on this rank" else "unusable"
        }
        return FailoverRecord(r.rank, r.releaseId, r.displayLabel(), why, "skipped")
    }

    /**
     * Call when the active rendition fails with [errorSummary]. Returns the mandated next step.
     *
     * [isExpiry] marks a failure of a mint whose window closed — the pre-load
     * check, or a 403/410 on a handle that already played. 9 Dec 2026 (re-mint,
     * G2): this is NOT a dead handle, and it must not hop to a runner-up of the
     * same rotted handle (the same failure wearing a different address) — the
     * machine re-presses the SAME handle (the redirector mints fresh per
     * request) up to [MAX_REMINT_ATTEMPTS] times per rendition per session, and
     * only then hands off with [HandoffWhy.EXPIRED_LINK], so the card can say
     * the link expired instead of the generic "nothing playable".
     *
     * [isGateRefusal] marks a 402 from our own redirector: the quality gate refused this
     * rung, and every copy of the rung shares the refusal (the gate is per print band,
     * not per handle). Retrying the same address and hopping to same-rung runner-ups
     * are both futile — each hop re-pays Media3's ~3 s of loader retries before it
     * 402s again — so a refusal skips straight to the next rank (or the handoff when
     * no rank remains), instead of burning the start budget on copies that cannot play.
     *
     * [beforeFirstFrame] is true while no first frame has landed (Session 155, S2).
     * A start failure must never retry the SAME rendition: re-pressing it re-pays
     * our redirector's 6-12 s live resolve for a file that just failed to start
     * (the S2 log shows 22 such presses in 2.5 min and no frame), burning the 30 s
     * start budget on the same unplayable copy instead of trying a different one.
     * So a start failure skips straight to a backup handle / the next rank. After
     * the first frame the policy's retry_same still applies — a mid-playback blip
     * is worth one same-file retry.
     *
     * [isDeadHandle] marks a 404/403/410 from our own redirector (Session 158,
     * S5): the handle has no playable source, so retrying the SAME address
     * after the first frame is futile for the same reason a start failure is —
     * the S5 log shows the player pressing dead handles ~1/sec until the
     * server's per-minute bucket 429'd the session. A dead handle hops to a
     * backup / the next rank at once, whenever it fails.
     *
     * [isRateLimited] marks a 429 from our own redirector (Batch C,
     * 2026-11-14, 429-storm audit): the per-IP play bucket (30/min) is full.
     * The bucket is per IP, not per rung, so a retry, a hop to a runner-up
     * and a step down a rank all re-press the same refused bucket — the
     * Robo run showed 85×429 in 215 presses, the machine walking the whole
     * ladder into 429s. So a 429 hands off at once as [HandoffWhy.RATE_LIMITED],
     * before the first frame and after it, with the retry budget untouched:
     * the viewer waits a moment and retries by hand from the give-up card.
     * Never an automatic re-press — Media3's exception carries no
     * Retry-After header to honour.
     *
     * [isLocalCopyAttempt] is the Session 159 (S5) exception to that rule: the
     * attempt that just failed was NOT the rendition's own address but the
     * loopback copy of it (`PlaybackService.handleLoad` prefers a kept/partial
     * file on disk over the live link). Retrying "the same rendition" here does
     * NOT re-press the failed source — the failover machine only ever holds the
     * bundle's own addresses, so the retry loads the redirector URL the local
     * copy stood in for. A kept copy that cannot play (a partial prefix of an
     * mp4 whose moov sits at the tail: the extractor seeks past the prefix,
     * the proxy answers 416, no frame ever lands) must fall back to the live
     * link at once, not hand off with "nothing playable" while the live link
     * was never tried — which is exactly what S5 showed (the player never
     * received a 302 on its first load; S4's identical title did). The
     * retry_same budget still bounds it: one local failure buys one live
     * attempt, and a second pre-frame failure hands off as before.
     *
     * [isDecodingFailed] marks a [PlaybackException.ERROR_CODE_DECODING_FAILED]
     * (MX idea #1, 2026-11-18): the decoder, not the copy, failed — AC-3 /
     * E-AC-3 / DTS / TrueHD audio the chip cannot decode. Together with
     * [isSoftwareDecoderAvailable] it is the S2 exception: a decode failure
     * retries the SAME rendition once with the software (FFmpeg) decoder
     * ([FailoverDecision.RetryWithSoftwareDecoder]) instead of hopping to
     * another copy, before the first frame and after it. Without the
     * software decoder there is nothing to retry with, so the flag alone
     * changes nothing; and one per rendition — a second decode failure
     * falls through to the ordinary hop path. It does not touch the
     * retry_same budget: a decoder retry and a network retry are
     * different kinds of second chance.
     *
     * [isStall] marks a mid-play stall (9 Dec 2026, AirFlix §3 parity):
     * the playhead made no progress for thirty seconds after the first
     * frame, with no player error. A stalled source will not heal by
     * re-pressing it — the same address that just sat still for thirty
     * seconds — so the retry_same budget is skipped exactly as it is for
     * a dead handle, and the machine hops straight to a backup handle /
     * the next rank. The one exception stays, as for a dead handle: a
     * stalled kept copy retries "the same rendition", which loads the live
     * link the copy stood in for ([isLocalCopyAttempt]). The cap on
     * consecutive stall hops lives with the watchdog
     * ([MidPlayStallWatchdog]), not here: by the time this flag is set,
     * the cap has already been checked.
     *
     * [currentDecoderMode] is the video decoder the player is built with
     * (MX idea #3, 2026-11-19). Once the #1 audio retry is spent — or when
     * it was never available (no FFmpeg AAR) — a decode failure retries the
     * SAME rendition once with the OTHER video decoder
     * ([FailoverDecision.RetryWithOtherDecoderMode]), because a video the
     * hardware decoder chokes on may still play in software, and vice
     * versa. The audio case pays one wasted retry for it: the error code
     * alone cannot say whether the audio or the video decoder failed, so a
     * title whose audio is undecodable in both modes spends the mode
     * fallback and then hops, exactly as it did before #3. One per
     * rendition, and it does not touch the retry_same budget either.
     */
    fun onFailure(
        errorSummary: String,
        isExpiry: Boolean = false,
        isGateRefusal: Boolean = false,
        beforeFirstFrame: Boolean = false,
        isDeadHandle: Boolean = false,
        isRateLimited: Boolean = false,
        isLocalCopyAttempt: Boolean = false,
        isDecodingFailed: Boolean = false,
        isSoftwareDecoderAvailable: Boolean = false,
        isStall: Boolean = false,
        currentDecoderMode: DecoderMode = DecoderMode.HARDWARE,
    ): FailoverDecision {
        // Session 121 (P-6): the summary may be a raw ExoPlayer code; the machine is the
        // single funnel every failure passes through, so translate it here — the Handoff
        // detail (the give-up card's message) and the FailoverRecord reason (the print
        // sheet's failover log) are both user-visible and both get human words.
        // An upstream 429 (no Retry-After) is a dead handle, not our
        // bucket — but humanizeErrorSummary's 429 branch says "slow
        // down", which is wrong for a hop. The flags tell them apart:
        // our bucket sets isRateLimited, an upstream 429 sets
        // isDeadHandle (see PlaybackService). Give the hop the
        // dead-link words instead.
        val displaySummary = if (isDeadHandle && errorSummary.contains("Response code: 429")) {
            "This copy is no longer on the server."
        } else {
            humanizeErrorSummary(errorSummary)
        }
        val index = activeIndex
        val current = renditions.getOrNull(index)
            ?: return FailoverDecision.Handoff(HandoffWhy.NO_CANDIDATE_LEFT, displaySummary, null)
        if (isExpiry) {
            // 9 Dec 2026 (re-mint, G2): an expired mint is not a dead
            // handle — the redirector mints a fresh upstream URL per
            // request, so re-pressing the SAME handle heals it. The
            // machine re-mints (same rendition, same position) up to
            // MAX_REMINT_ATTEMPTS per rendition per session, with
            // doubling backoff; only when those are spent does it hand
            // off as EXPIRED_LINK, keeping the honest "this link is dead"
            // card for a handle that is genuinely dead. The pre-load
            // check and a mid-play 403/410 both arrive here.
            val usedSoFar = (reMintAttemptsByIndex[index] ?: 0) + 1
            reMintAttemptsByIndex[index] = usedSoFar
            if (usedSoFar <= MAX_REMINT_ATTEMPTS) {
                val reMintRecord = FailoverRecord(
                    current.rank, current.releaseId, current.displayLabel(),
                    displaySummary, "re-minted the same handle (attempt $usedSoFar of $MAX_REMINT_ATTEMPTS)",
                )
                _log.add(reMintRecord)
                return FailoverDecision.ReMint(
                    index,
                    nextReMintBackoffMs(usedSoFar),
                    reMintRecord,
                )
            }
            val record = FailoverRecord(current.rank, current.releaseId, current.displayLabel(), displaySummary, "expired")
            _log.add(record)
            return FailoverDecision.Handoff(HandoffWhy.EXPIRED_LINK, displaySummary, record)
        }
        if (isGateRefusal) {
            // The gate refused the whole rung: no retry, no same-rung hop — the next
            // rank (or the honest give-up) is the only move that can play.
            val record = FailoverRecord(
                current.rank, current.releaseId, current.displayLabel(),
                displaySummary, "gate refused this rung",
            )
            return advanceToNextRank(index, displaySummary, record, HandoffWhy.GATE_REFUSED)
        }
        if (isRateLimited) {
            // Batch C (2026-11-14, 429-storm audit): the per-IP play bucket is
            // full. Hopping to a runner-up or stepping down a rank would only
            // re-press the same refused bucket — the Robo run showed 85×429 in
            // 215 presses, the machine walking the whole ladder into 429s. So
            // the machine hands off at once, before the first frame and after
            // it, with the retry budget untouched: the viewer waits a moment
            // and retries by hand from the give-up card.
            val record = FailoverRecord(
                current.rank, current.releaseId, current.displayLabel(),
                displaySummary, "rate limited — paused",
            )
            _log.add(record)
            return FailoverDecision.Handoff(HandoffWhy.RATE_LIMITED, displaySummary, record)
        }
        val record = FailoverRecord(current.rank, current.releaseId, current.displayLabel(), displaySummary, "")

        if (isDecodingFailed && isSoftwareDecoderAvailable && index !in softwareRetryUsedByIndex) {
            // MX idea #1 (2026-11-18): a decode failure is a decoder problem,
            // not a dead copy — and it is the S2 exception. A start failure
            // normally never retries the SAME rendition (re-paying the 6-12 s
            // resolve for a file that just failed to start), but a decode
            // failure means the decoder, not the copy, failed: the software
            // decoder gets one shot at the same file before the machine hops
            // to another copy, and if every copy carries the same audio the
            // viewer keeps the best one instead of the give-up card. One per
            // rendition: the retry is consumed here, so a second decode
            // failure falls through to the ordinary hop path below. It does
            // not touch the retry_same budget — a decoder retry and a network
            // retry are different kinds of second chance.
            softwareRetryUsedByIndex.add(index)
            val swRecord = record.copy(action = "retried with the software decoder")
            _log.add(swRecord)
            return FailoverDecision.RetryWithSoftwareDecoder(index, swRecord)
        }

        if (isDecodingFailed && index !in modeFallbackUsedByIndex) {
            // MX idea #3 (2026-11-19): the decoder, not the copy, failed —
            // and the #1 audio retry above is either spent or was never
            // available (no FFmpeg AAR). One shot at the same file with the
            // OTHER video decoder before the machine hops: a video the
            // hardware decoder chokes on may still play in software. One
            // per rendition, so a second decode failure falls through to
            // the ordinary hop path below. It does not touch the retry_same
            // budget — a decoder retry and a network retry are different
            // kinds of second chance — and it fires before the first frame
            // and after it, for the same reason #1 does.
            modeFallbackUsedByIndex.add(index)
            val targetMode = currentDecoderMode.other()
            val modeWord = if (targetMode == DecoderMode.SOFTWARE) "software" else "hardware"
            val modeRecord = record.copy(action = "switched to the $modeWord decoder and retried")
            _log.add(modeRecord)
            return FailoverDecision.RetryWithOtherDecoderMode(index, targetMode, modeRecord)
        }

        // Read-modify-write instead of `HashMap.merge`: `merge` is a Java 8 default method and
        // lint correctly refuses it against minSdk 21 (it ships in API 24). The count below is
        // only ever read on this thread, so the atomicity `merge` would have bought is not a
        // behaviour this class depends on.
        val usedSoFar = (attemptsByIndex[index] ?: 0) + 1
        attemptsByIndex[index] = usedSoFar

        return when {
            // retry_same budget still available for THIS candidate — but
            // never before the first frame (see [beforeFirstFrame] above):
            // a start failure hops to a different file at once. And never
            // for a dead handle (see [isDeadHandle] above): a 404 means
            // "no playable source for that handle", and re-pressing the
            // same address can only re-pay the resolve and trip the
            // server's rate bucket. And never for a mid-play stall (see
            // [isStall] above): the address just sat still for thirty
            // seconds, and a second press buys another thirty. Except when
            // the failed attempt was the loopback copy, not the rendition's
            // own address (see [isLocalCopyAttempt] above): then the retry
            // loads the live link, not the failed copy.
            (!beforeFirstFrame || isLocalCopyAttempt) && !isDeadHandle &&
                (!isStall || isLocalCopyAttempt) && usedSoFar <= policy.retrySame -> {
                _log.add(record.copy(action = "retried (same rank)"))
                FailoverDecision.RetrySame(
                    index,
                    policy.backoffMs,
                    record.copy(
                        action = if (isLocalCopyAttempt) "kept copy failed — trying the live link" else "retry",
                    ),
                )
            }

            !policy.thenNextRank -> {
                _log.add(record.copy(action = "stopped (policy)"))
                FailoverDecision.Handoff(HandoffWhy.NO_CANDIDATE_LEFT, displaySummary, record.copy(action = "stopped"))
            }

            else -> {
                // Same rung first, other copies next: a different server serving the
                // same quality is not a downgrade, so it costs no rank and says nothing.
                val backup = nextBackupFor(index)
                if (backup != null) {
                    _log.add(record.copy(action = "silent hop within rung"))
                    return FailoverDecision.AdvanceBackup(
                        index = index,
                        streamId = backup.first,
                        playUrl = backup.second,
                        record = record.copy(action = "hopped to a runner-up of this rung"),
                        backoffMs = nextHopBackoffMs(),
                    )
                }
                advanceToNextRank(index, displaySummary, record)
            }
        }
    }

    /**
     * Move to the next playable rank after this one, or hand off when no rank remains.
     * Shared by the ordinary exhaustion path and the gate-refusal path, so both agree
     * about what "no candidates remain" means.
     */
    private fun advanceToNextRank(
        index: Int,
        displaySummary: String,
        record: FailoverRecord,
        handoffWhy: HandoffWhy = HandoffWhy.NO_CANDIDATE_LEFT,
    ): FailoverDecision {
        ranksBurned += 1
        val next = (index + 1 until renditions.size).firstOrNull { isPlayable(it) }
        // A record that already names its action (the gate refusal) keeps it; the
        // ordinary path arrives with a blank action and gets the generic one.
        _log.add(record.copy(action = record.action.ifBlank { "died → failover" }))
        // Walk forward while candidates are keep-only/none — record each skip honestly.
        var probe = next
        while (probe != null && !isPlayable(probe)) {
            val skipped = renditions[probe]
            _log.add(skipRecord(probe, skipped))
            probe = (probe + 1 until renditions.size).firstOrNull { isPlayable(it) }
        }
        return when {
            probe != null && ranksBurned < policy.maxRanks -> {
                activeIndex = probe
                val target = renditions[probe]
                FailoverDecision.Advance(probe, target.displayLabel(), record, backoffMs = nextHopBackoffMs())
            }
            probe != null && ranksBurned >= policy.maxRanks -> {
                // §5: never beyond max_ranks, even if a later rank looks alive.
                FailoverDecision.Handoff(
                    handoffWhy,
                    "Reached max_ranks=${policy.maxRanks} without stable playback",
                    record.copy(action = "stopped (max_ranks)"),
                )
            }
            else -> FailoverDecision.Handoff(
                handoffWhy,
                displaySummary,
                record.copy(action = "no candidates remain"),
            )
        }
    }

    /**
     * The first candidate that could only be kept, if any — the handoff UI offers it instead of
     * pretending there was no such link. Quality words only, so this cannot name a hoster.
     */
    fun keepOnlyFallback(): PlaybackRendition? =
        renditions.firstOrNull { !it.playback.playUrl.isNullOrBlank() }

}
