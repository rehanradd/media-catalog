package com.raddstream.app.data.cache

/**
 * A file the storage manager may consider keeping or deleting. Plain snapshot so the
 * eviction ordering is pure and unit-testable (the Android layer fills this from Room +
 * [android.os.StatFs]).
 */
data class EvictionCandidate(
    val fileId: String,
    val sizeBytes: Long,
    val origin: CacheOrigin,
    val lastAccessElapsedRealtime: Long,
    /** How useful it is to the user right now: plays/watch count. 0 = never watched. */
    val watchCount: Int,
    val referencedByRunningTask: Boolean,
    val isTemporary: Boolean,
    val isComplete: Boolean,
) {
    /** Files the user kept, and files a live task owns, are protected from eviction. */
    val isProtected: Boolean
        get() = origin == CacheOrigin.USER_KEEP || referencedByRunningTask

    /**
     * Lower = evict first. Protected files sort last via the planner, so their raw score is
     * not meaningful here. Ordering within evictable files:
     *   temp junk  <  incomplete previews  <  completed previews
     *   then lowest watchCount first, then oldest lastAccess first.
     */
    fun usefulnessScore(nowElapsedRealtime: Long): Int {
        var score = 0
        if (isTemporary) score -= 100
        if (!isComplete) score -= 30
        score += watchCount.coerceAtMost(20)
        // recency bonus: touched within the last hour scores higher
        val idleMillis = (nowElapsedRealtime - lastAccessElapsedRealtime).coerceAtLeast(0L)
        if (idleMillis < 3_600_000L) score += 10
        return score
    }
}

/** Result of an eviction plan: an ordered list of files to delete and how much they free. */
data class EvictionPlan(
    val deletions: List<EvictionCandidate>,
    val freedBytes: Long,
    val sufficient: Boolean,
    val protectedBytesRetained: Long,
    /**
     * C-5: user-kept files removed under the keeps budget, least-recently-used first.
     * Kept separate from [deletions] on purpose — [EvictionCandidate.isProtected] is true for
     * every USER_KEEP, so a caller that filters protected files (the right default) would
     * silently skip these. Only a caller that means to enforce the keeps budget executes them.
     */
    val keepsEvictions: List<EvictionCandidate> = emptyList(),
)

/** The state of the user-keeps budget, for the Downloads storage warning. */
data class KeepsBudgetStatus(
    val usedBytes: Long,
    val budgetBytes: Long,
    /** True once keeps reach 75% of the budget — the Downloads screen warns from here. */
    val approachingBudget: Boolean,
    val overBudget: Boolean,
) {
    val usedFraction: Float get() = if (budgetBytes > 0) usedBytes.toFloat() / budgetBytes.toFloat() else 0f
}

/**
 * Storage limits for the cache workspace. All values in bytes.
 *
 * @param hardCeilingBytes the app-imposed ceiling on total cache usage (the "never be the
 *        reason the phone runs out of space" cap), a user setting.
 * @param lowStorageFloorBytes the OS free-space level below which we aggressively evict
 *        before accepting any new write.
 * @param perFileMaxBytes single-file cap so one 4K remaster cannot hog the workspace.
 * @param keepsBudgetBytes total bytes user-kept files may occupy (C-5). Keeps are permanent,
 *        so without their own budget they can fill the whole ceiling and block every new
 *        keep; enforced LRU among keeps, never by deleting a preview.
 */
data class StorageLimits(
    val hardCeilingBytes: Long,
    val lowStorageFloorBytes: Long,
    val perFileMaxBytes: Long,
    val keepsBudgetBytes: Long = DEFAULT_KEEPS_BUDGET_BYTES,
) {
    companion object {
        /** C-5: keeps get half the 16 GiB ceiling — enough for several saved movies. */
        const val DEFAULT_KEEPS_BUDGET_BYTES: Long = 8L * 1024 * 1024 * 1024 // 8 GiB
    }
}

/** Verdict for an incoming write of [requestedBytes] given [currentUsedBytes]. */
sealed class AdmitDecision {
    object Admit : AdmitDecision()
    data class EvictThenAdmit(val plan: EvictionPlan) : AdmitDecision()
    data class RejectTooBigForCeiling(val requestedBytes: Long, val ceilingHeadroom: Long) : AdmitDecision()
    data class RejectPerFileCap(val requestedBytes: Long, val perFileMaxBytes: Long) : AdmitDecision()
    data class RejectNoEvictableHeadroom(val stillNeededBytes: Long) : AdmitDecision()
    /**
     * C-5: a new keep would push user-kept files over the keeps budget and even the
     * least-recently-used keeps cannot cover the excess (they are all held by a running
     * task, or there is nothing to evict). The caller refuses the keep honestly instead
     * of deleting a keep the viewer is watching.
     */
    data class RejectKeepsBudgetExceeded(
        val requestedBytes: Long,
        val keepsUsedBytes: Long,
        val keepsBudgetBytes: Long,
    ) : AdmitDecision()
}

/**
 * Decides what to delete and whether a write may proceed, given the hostile cases: disk full,
 * OS cache pressure, per-file and per-workspace quotas, a hard ceiling. It never deletes a
 * user-kept file or a file a running task owns. It frees the *least useful* bytes first.
 */
object EvictionPlanner {

    /** Sort candidates evict-first (lowest usefulness, then oldest access, then id). */
    fun orderedForEviction(candidates: List<EvictionCandidate>, nowElapsedRealtime: Long): List<EvictionCandidate> =
        candidates
            .filterNot { it.isProtected }
            .sortedWith(
                compareBy<EvictionCandidate> { it.usefulnessScore(nowElapsedRealtime) }
                    .thenBy { it.lastAccessElapsedRealtime }
                    .thenBy { it.fileId }
            )

    /**
     * Build a deletion plan to free at least [bytesToFree], evicting least-useful first and
     * never touching protected files. If the evictable pool cannot supply enough, the plan is
     * returned with `sufficient = false` so the caller can refuse the write rather than delete
     * something it must not.
     */
    fun plan(
        candidates: List<EvictionCandidate>,
        bytesToFree: Long,
        nowElapsedRealtime: Long,
    ): EvictionPlan {
        if (bytesToFree <= 0L) {
            return EvictionPlan(emptyList(), 0L, true, protectedBytes(candidates))
        }
        val ordered = orderedForEviction(candidates, nowElapsedRealtime)
        val chosen = ArrayList<EvictionCandidate>()
        var freed = 0L
        for (c in ordered) {
            chosen.add(c)
            freed += c.sizeBytes
            if (freed >= bytesToFree) break
        }
        return EvictionPlan(
            deletions = chosen,
            freedBytes = freed,
            sufficient = freed >= bytesToFree,
            protectedBytesRetained = protectedBytes(candidates),
        )
    }

    /** Bytes currently held by user-kept files — the numerator of the keeps budget. */
    fun keepsUsedBytes(candidates: List<EvictionCandidate>): Long =
        candidates.filter { it.origin == CacheOrigin.USER_KEEP }.sumOf { it.sizeBytes }

    /** Where the keeps budget stands, for the user-visible warning on the Downloads screen. */
    fun keepsBudgetStatus(candidates: List<EvictionCandidate>, limits: StorageLimits): KeepsBudgetStatus {
        val used = keepsUsedBytes(candidates)
        return KeepsBudgetStatus(
            usedBytes = used,
            budgetBytes = limits.keepsBudgetBytes,
            approachingBudget = used >= limits.keepsBudgetBytes * 3 / 4,
            overBudget = used > limits.keepsBudgetBytes,
        )
    }

    /**
     * Sort user-kept files least-recently-used first — the order the keeps budget evicts in.
     * A keep a running task holds is never listed: deleting under a live writer would corrupt
     * an in-flight download, so the budget refuses instead (see
     * [AdmitDecision.RejectKeepsBudgetExceeded]).
     */
    fun orderedKeepsForEviction(candidates: List<EvictionCandidate>): List<EvictionCandidate> =
        candidates
            .filter { it.origin == CacheOrigin.USER_KEEP && !it.referencedByRunningTask }
            .sortedWith(
                compareBy<EvictionCandidate> { it.lastAccessElapsedRealtime }
                    .thenBy { it.fileId }
            )

    /**
     * Build a deletion plan that frees at least [bytesToFree] from user-kept files only,
     * LRU first. The chosen keeps land in [EvictionPlan.keepsEvictions], not [EvictionPlan.deletions],
     * so callers that filter protected files never execute them by accident.
     */
    fun planKeepsEviction(
        candidates: List<EvictionCandidate>,
        bytesToFree: Long,
    ): EvictionPlan {
        if (bytesToFree <= 0L) {
            return EvictionPlan(emptyList(), 0L, true, protectedBytes(candidates))
        }
        val ordered = orderedKeepsForEviction(candidates)
        val chosen = ArrayList<EvictionCandidate>()
        var freed = 0L
        for (c in ordered) {
            chosen.add(c)
            freed += c.sizeBytes
            if (freed >= bytesToFree) break
        }
        return EvictionPlan(
            deletions = emptyList(),
            freedBytes = freed,
            sufficient = freed >= bytesToFree,
            protectedBytesRetained = protectedBytes(candidates) - freed,
            keepsEvictions = chosen,
        )
    }

    /**
     * The gate before any write. Combines the hard ceiling, the per-file cap, the keeps
     * budget, and the OS low-storage floor into one decision. [osFreeBytes] is what the volume
     * actually has; [currentUsedBytes] is what the cache workspace currently occupies.
     *
     * C-4: a write that exceeds the remaining ceiling headroom no longer fails outright
     * while expirable previews sit in the cache — the planner evicts least-useful previews
     * first and only rejects when nothing evictable can cover the shortfall. Evicting frees
     * bytes for both the ceiling and the OS floor, so one plan covers the larger deficit.
     *
     * C-5: a write that will become a user keep ([incomingOrigin] == USER_KEEP) must also
     * fit the keeps budget; the excess is covered by evicting the least-recently-used keeps.
     * Previews never evict keeps and never count against the keeps budget.
     */
    fun admit(
        requestedBytes: Long,
        currentUsedBytes: Long,
        osFreeBytes: Long,
        limits: StorageLimits,
        candidates: List<EvictionCandidate>,
        nowElapsedRealtime: Long,
        /** Origin the incoming write will carry — a USER_KEEP competes for the keeps budget too. */
        incomingOrigin: CacheOrigin = CacheOrigin.AUTO_PREVIEW,
    ): AdmitDecision {
        if (requestedBytes <= 0L) return AdmitDecision.Admit

        if (requestedBytes > limits.perFileMaxBytes) {
            return AdmitDecision.RejectPerFileCap(requestedBytes, limits.perFileMaxBytes)
        }

        val ceilingHeadroom = (limits.hardCeilingBytes - currentUsedBytes).coerceAtLeast(0L)
        val ceilingDeficit = (requestedBytes - ceilingHeadroom).coerceAtLeast(0L)
        val deficitForFloor = (limits.lowStorageFloorBytes - osFreeBytes).coerceAtLeast(0L)
        val previewDeficit = maxOf(ceilingDeficit, deficitForFloor)

        val keepsUsed = keepsUsedBytes(candidates)
        val keepsExcess = if (incomingOrigin == CacheOrigin.USER_KEEP) {
            (keepsUsed + requestedBytes - limits.keepsBudgetBytes).coerceAtLeast(0L)
        } else {
            0L
        }

        if (previewDeficit == 0L && keepsExcess == 0L) return AdmitDecision.Admit

        val previewPlan = plan(candidates, previewDeficit, nowElapsedRealtime)
        val keepsPlan = planKeepsEviction(candidates, keepsExcess)
        val combined = EvictionPlan(
            deletions = previewPlan.deletions,
            freedBytes = previewPlan.freedBytes + keepsPlan.freedBytes,
            sufficient = previewPlan.sufficient && keepsPlan.sufficient,
            protectedBytesRetained = protectedBytes(candidates) - keepsPlan.freedBytes,
            keepsEvictions = keepsPlan.keepsEvictions,
        )
        if (combined.sufficient) return AdmitDecision.EvictThenAdmit(combined)

        // Nothing evictable at all and the ceiling is the binding constraint: keep the
        // historical refusal, so a file that simply cannot fit still reads as "too big for
        // the ceiling" rather than "no evictable headroom".
        if (ceilingDeficit > 0L && previewPlan.freedBytes == 0L && keepsPlan.freedBytes == 0L) {
            return AdmitDecision.RejectTooBigForCeiling(requestedBytes, ceilingHeadroom)
        }
        if (keepsExcess > 0L && !keepsPlan.sufficient) {
            return AdmitDecision.RejectKeepsBudgetExceeded(requestedBytes, keepsUsed, limits.keepsBudgetBytes)
        }
        return AdmitDecision.RejectNoEvictableHeadroom(
            (previewDeficit - previewPlan.freedBytes).coerceAtLeast(0L) +
                (keepsExcess - keepsPlan.freedBytes).coerceAtLeast(0L)
        )
    }

    private fun protectedBytes(candidates: List<EvictionCandidate>): Long =
        candidates.filter { it.isProtected }.sumOf { it.sizeBytes }
}
