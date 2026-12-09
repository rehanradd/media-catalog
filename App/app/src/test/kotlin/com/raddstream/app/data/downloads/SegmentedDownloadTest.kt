package com.raddstream.app.data.downloads

import com.raddstream.app.data.cache.NetworkClass
import java.io.File
import java.io.IOException
import java.nio.file.Files
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.async
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import okhttp3.Call
import okhttp3.Callback
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import okio.BufferedSource
import okio.Source
import okio.Timeout
import okio.buffer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

/**
 * R3 — segmented parallel downloads: the plan, the journal, the engine's
 * resume/partial/fallback contract, and the real OkHttp fetcher's Range
 * behaviour — all without a socket (a fake fetcher, plus an OkHttp
 * interceptor answering Range requests from memory).
 *
 * The rule under test throughout: a partial file is NEVER marked READY —
 * an unfinished download ends Partial with its journal intact, and a
 * resume re-fetches only the missing segments.
 */
class SegmentedDownloadTest {

    // Big enough to actually split: 4 × 256 KB + 4 B → 4 segments of
    // 262,145 B (planSegments only splits at MIN_SEGMENT_BYTES = 256 KB
    // per segment, so a 1 KB file would come back as one range).
    private val fileBytes = ByteArray(4 * 256 * 1024 + 4) { (it % 251).toByte() }

    // ── plan ─────────────────────────────────────────────────────────────────

    @Test
    fun `plan tiles the file exactly with the remainder spread over the first segments`() {
        val ranges = planSegments(4 * 256 * 1024 + 1L, 4)
        assertEquals(4, ranges.size)
        assertEquals(listOf(262_145L, 262_144L, 262_144L, 262_144L), ranges.map { it.length })
        assertEquals(0L, ranges.first().start)
        assertEquals(4 * 256 * 1024 + 1L, ranges.last().endExclusive)
        ranges.zipWithNext { a, b -> assertEquals(a.endExclusive, b.start) }
    }

    @Test
    fun `plan never exceeds eight segments`() {
        assertEquals(8, planSegments(100_000_000, 16).size)
    }

    @Test
    fun `a small file is one segment whatever the caller asks`() {
        assertEquals(1, planSegments(512, 4).size)
        // MIN_SEGMENT_BYTES is the planner's floor (256 KB per segment) —
        // not MIN_SEGMENTED_BYTES (1 MB), which is segmentCountFor's floor
        // for bothering to split at all.
        assertEquals(1, planSegments(MIN_SEGMENT_BYTES - 1, 4).size)
    }

    @Test
    fun `a file too small to split at the minimum segment size stays whole`() {
        // 300 KB / 256 KB minimum = 1 segment, not 2 slivers.
        assertEquals(1, planSegments(300 * 1024, 4).size)
    }

    // ── segment count gate ───────────────────────────────────────────────────

    @Test
    fun `four segments only on unmetered wi-fi with a file worth splitting`() {
        assertEquals(4, segmentCountFor(NetworkClass.WIFI, false, 10L * 1024 * 1024))
        assertEquals(1, segmentCountFor(NetworkClass.MOBILE, false, 10L * 1024 * 1024))
        assertEquals(1, segmentCountFor(NetworkClass.WIFI, true, 10L * 1024 * 1024))
        assertEquals(1, segmentCountFor(NetworkClass.NONE, false, 10L * 1024 * 1024))
        assertEquals(1, segmentCountFor(NetworkClass.WIFI, false, 512))
    }

    // ── journal ──────────────────────────────────────────────────────────────

    @Test
    fun `journal round-trips through its encoding`() {
        val journal = SegmentJournal.fresh(1_000, planSegments(1_000, 4))
        val decoded = SegmentJournal.decode(journal.encode())
        assertEquals(journal, decoded)
    }

    @Test
    fun `journal decode rejects corrupt gapped and overlapping journals`() {
        assertNull(SegmentJournal.decode(null))
        assertNull(SegmentJournal.decode(""))
        assertNull(SegmentJournal.decode("garbage"))
        assertNull(SegmentJournal.decode("1000|0:0-250:250,1:300-500:0"))
        assertNull(SegmentJournal.decode("1000|0:0-250:250,1:200-500:0"))
        assertNull(SegmentJournal.decode("1000|0:0-250:250,1:250-500:9999"))
        assertNull(SegmentJournal.decode("999|0:0-250:250,1:250-500:0"))
    }

    @Test
    fun `journal marks a segment done only when every byte landed`() {
        val journal = SegmentJournal.fresh(1_000, planSegments(1_000, 4))
        assertFalse(journal.isComplete())
        assertEquals(0L, journal.bytesDownloaded())
        val done = journal.copy(
            segments = journal.segments.map { it.copy(downloadedBytes = it.range.length, done = true) },
        )
        assertTrue(done.isComplete())
        assertEquals(1_000L, done.bytesDownloaded())
        assertTrue(done.missingIndices().isEmpty())
    }

    // ── contiguous prefix (the single-connection seed) ───────────────────────
    //
    // 7 Dec 2026 (build 2815 resume regression): when the segmented path
    // falls back to the single connection, the seed copies the journal's
    // contiguous prefix instead of discarding the temp file — so these
    // pins are the resume proof, not just arithmetic. The total is exactly
    // four minimum segments (4 × 256 KB), so planSegments splits it four ways.

    private val prefixTotal = 4L * 256 * 1024
    private val prefixSegment = 256L * 1024

    @Test
    fun `contiguous prefix is the whole file when every segment is done`() {
        val journal = SegmentJournal.fresh(prefixTotal, planSegments(prefixTotal, 4))
        val done = journal.copy(
            segments = journal.segments.map { it.copy(downloadedBytes = it.range.length, done = true) },
        )
        assertEquals(prefixTotal, done.contiguousPrefixBytes())
    }

    @Test
    fun `contiguous prefix is zero when the first segment never started`() {
        val journal = SegmentJournal.fresh(prefixTotal, planSegments(prefixTotal, 4))
        assertEquals(0L, journal.contiguousPrefixBytes())
    }

    @Test
    fun `contiguous prefix counts the partial head of the first unfinished segment`() {
        val journal = SegmentJournal.fresh(prefixTotal, planSegments(prefixTotal, 4))
        val partial = journal.copy(
            segments = journal.segments.mapIndexed { index, state ->
                when (index) {
                    0 -> state.copy(downloadedBytes = state.range.length, done = true)
                    1 -> state.copy(downloadedBytes = 100L, done = false)
                    else -> state
                }
            },
        )
        assertEquals(prefixSegment + 100L, partial.contiguousPrefixBytes())
    }

    @Test
    fun `contiguous prefix stops at the first gap even when later segments are done`() {
        val journal = SegmentJournal.fresh(prefixTotal, planSegments(prefixTotal, 4))
        val gapped = journal.copy(
            segments = journal.segments.mapIndexed { index, state ->
                when (index) {
                    0 -> state.copy(downloadedBytes = state.range.length, done = true)
                    1 -> state.copy(downloadedBytes = 0L, done = false)
                    2 -> state.copy(downloadedBytes = state.range.length, done = true)
                    else -> state
                }
            },
        )
        assertEquals(prefixSegment, gapped.contiguousPrefixBytes())
    }

    @Test
    fun `contiguous prefix never trusts a count past the segment end`() {
        val journal = SegmentJournal.fresh(prefixTotal, planSegments(prefixTotal, 4))
        val lying = journal.copy(
            segments = journal.segments.mapIndexed { index, state ->
                if (index == 0) state.copy(downloadedBytes = 999_999L, done = false) else state
            },
        )
        assertEquals(prefixSegment, lying.contiguousPrefixBytes())
    }

    // ── engine with a fake fetcher ───────────────────────────────────────────

    /** In-memory fetcher: serves [bytes] per Range, with scripted failures per segment. */
    private class FakeFetcher(
        private val bytes: ByteArray,
        /** Segment index -> failures to throw before succeeding. */
        private val failFirst: Map<Int, Int> = emptyMap(),
        /** Segments that never succeed. */
        private val alwaysFail: Set<Int> = emptySet(),
        private val rangeSupported: Boolean = true,
        /** Segment index -> raw IOException to throw from the fetch (DL-1: a disk-full write). */
        private val throwIo: Map<Int, IOException> = emptyMap(),
        /** Probe failures to throw before succeeding (7 Dec 2026, flaky retry). */
        private val failProbeFirst: Int = 0,
        /** Probe failure kind that never succeeds. */
        private val alwaysFailProbe: SegmentFailureKind? = null,
    ) : SegmentFetcher {
        val fetchedIndices = ArrayList<Int>()
        private val attempts = HashMap<Int, Int>()
        var probeAttempts = 0
            private set

        override suspend fun probe(url: String): RangeProbe {
            probeAttempts++
            alwaysFailProbe?.let { throw SegmentFetchException(it, message = "probe always fails") }
            if (probeAttempts <= failProbeFirst) {
                throw SegmentFetchException(SegmentFailureKind.IO, message = "connection dropped")
            }
            return RangeProbe(rangeSupported, bytes.size.toLong(), "video/mp4")
        }

        override suspend fun fetch(
            url: String,
            range: SegmentRange,
            alreadyDone: Long,
            write: (ByteArray, Int, Int) -> Unit,
        ): Long {
            val attempt = (attempts[range.index] ?: 0) + 1
            attempts[range.index] = attempt
            fetchedIndices.add(range.index)
            throwIo[range.index]?.let { throw it }
            if (range.index in alwaysFail) {
                throw SegmentFetchException(SegmentFailureKind.IO, message = "always down")
            }
            if (attempt <= (failFirst[range.index] ?: 0)) {
                throw SegmentFetchException(SegmentFailureKind.IO, message = "transient")
            }
            val start = (range.start + alreadyDone).toInt()
            val end = range.endExclusive.toInt()
            val chunk = bytes.copyOfRange(start, end)
            val half = chunk.size / 2
            if (half > 0) write(chunk, 0, half)
            write(chunk, half, chunk.size - half)
            return (end - start).toLong()
        }
    }

    private fun tempDir(): File = Files.createTempDirectory("seg-test").toFile()

    private fun engine(fetcher: SegmentFetcher): SegmentedDownloader =
        SegmentedDownloader(fetcher, backoffMs = { _, _ -> 0L })

    @Test
    fun `all segments complete and reassemble in order`() = runBlocking {
        val dir = tempDir()
        try {
            val temp = File(dir, "out.tmp")
            val fetcher = FakeFetcher(fileBytes)
            val journal = SegmentJournal.fresh(fileBytes.size.toLong(), planSegments(fileBytes.size.toLong(), 4))
            val outcome = engine(fetcher).download("https://host.test/file", temp, journal) { _, _ -> }
            assertTrue(outcome is SegmentedOutcome.Complete)
            assertEquals("video/mp4", (outcome as SegmentedOutcome.Complete).contentType)
            assertTrue(outcome.journal.isComplete())
            assertEquals(fileBytes.toList(), temp.readBytes().toList())
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun `a transient segment failure retries and still completes`() = runBlocking {
        val dir = tempDir()
        try {
            val temp = File(dir, "out.tmp")
            val fetcher = FakeFetcher(fileBytes, failFirst = mapOf(1 to 2))
            val journal = SegmentJournal.fresh(fileBytes.size.toLong(), planSegments(fileBytes.size.toLong(), 4))
            val outcome = engine(fetcher).download("https://host.test/file", temp, journal) { _, _ -> }
            assertTrue(outcome is SegmentedOutcome.Complete)
            assertEquals(fileBytes.toList(), temp.readBytes().toList())
        } finally {
            dir.deleteRecursively()
        }
    }

    // 7 Dec 2026 (flaky failed-load retry): the probe is the download's
    // first request, and it used to get NO retry — one dropped connection
    // failed the whole download at 0 bytes (the build-2829 device proof:
    // second tap, row Queued at 0% then FAILED). The probe retries a
    // transient failure the way a segment fetch already does; a dead
    // source (404/410) and a refused host (403) still end at once.

    @Test
    fun `a transient probe failure retries and still completes`() = runBlocking {
        val dir = tempDir()
        try {
            val temp = File(dir, "out.tmp")
            val fetcher = FakeFetcher(fileBytes, failProbeFirst = 2)
            val journal = SegmentJournal.fresh(fileBytes.size.toLong(), planSegments(fileBytes.size.toLong(), 4))
            val outcome = engine(fetcher).download("https://host.test/file", temp, journal) { _, _ -> }
            assertTrue("a twice-dropped probe must still complete: $outcome", outcome is SegmentedOutcome.Complete)
            assertEquals(3, fetcher.probeAttempts)
            assertEquals(fileBytes.toList(), temp.readBytes().toList())
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun `a probe that never answers fails after the retry budget, never completes`() = runBlocking {
        val dir = tempDir()
        try {
            val temp = File(dir, "out.tmp")
            val fetcher = FakeFetcher(fileBytes, alwaysFailProbe = SegmentFailureKind.IO)
            val journal = SegmentJournal.fresh(fileBytes.size.toLong(), planSegments(fileBytes.size.toLong(), 4))
            val outcome = engine(fetcher).download("https://host.test/file", temp, journal) { _, _ -> }
            assertTrue("a dead probe must fail: $outcome", outcome is SegmentedOutcome.Failed)
            assertEquals(1 + MAX_SEGMENT_RETRIES, fetcher.probeAttempts)
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun `a 404 probe fails at once without retrying`() = runBlocking {
        val dir = tempDir()
        try {
            val temp = File(dir, "out.tmp")
            val fetcher = FakeFetcher(fileBytes, alwaysFailProbe = SegmentFailureKind.HTTP_404)
            val journal = SegmentJournal.fresh(fileBytes.size.toLong(), planSegments(fileBytes.size.toLong(), 4))
            val outcome = engine(fetcher).download("https://host.test/file", temp, journal) { _, _ -> }
            assertTrue("a 404 probe must fail: $outcome", outcome is SegmentedOutcome.Failed)
            assertEquals("link_expired", (outcome as SegmentedOutcome.Failed).kind)
            assertEquals(1, fetcher.probeAttempts)
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun `a 403 probe falls back to one connection at once`() = runBlocking {
        val dir = tempDir()
        try {
            val temp = File(dir, "out.tmp")
            val fetcher = FakeFetcher(fileBytes, alwaysFailProbe = SegmentFailureKind.HTTP_403)
            val journal = SegmentJournal.fresh(fileBytes.size.toLong(), planSegments(fileBytes.size.toLong(), 4))
            val outcome = engine(fetcher).download("https://host.test/file", temp, journal) { _, _ -> }
            assertTrue(outcome is SegmentedOutcome.FallbackToSingle)
            assertEquals(1, fetcher.probeAttempts)
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun `a segment that never succeeds ends partial with the other bytes on disk`() = runBlocking {
        val dir = tempDir()
        try {
            val temp = File(dir, "out.tmp")
            val fetcher = FakeFetcher(fileBytes, alwaysFail = setOf(2))
            val journal = SegmentJournal.fresh(fileBytes.size.toLong(), planSegments(fileBytes.size.toLong(), 4))
            val outcome = engine(fetcher).download("https://host.test/file", temp, journal) { _, _ -> }
            assertTrue(outcome is SegmentedOutcome.Partial)
            val partial = outcome as SegmentedOutcome.Partial
            assertEquals(listOf(2), partial.missingSegments)
            // The finished segments' bytes are on disk, exactly where they belong.
            val bytes = temp.readBytes()
            assertEquals(fileBytes[0].toInt(), bytes[0].toInt())
            // First byte of segment 3 (3 × 262,145) — segment 2's range is zeros.
            assertEquals(fileBytes[786_435].toInt(), bytes[786_435].toInt())
            // The journal still proves the done segments — a resume trusts it.
            assertEquals(listOf(2), partial.journal.missingIndices())
            assertEquals(786_435L, partial.journal.bytesDownloaded())
        } finally {
            dir.deleteRecursively()
        }
    }

    // DL-1 (7 Dec 2026): a full disk mid-write is a failed save, never a
    // missing segment — the row must read "Could not save the file", not
    // "N of M parts did not finish", and a retry must not re-download
    // into the same full disk.

    @Test
    fun `a disk-full write fails the download as save_failed, never partial`() = runBlocking {
        val dir = tempDir()
        try {
            val temp = File(dir, "out.tmp")
            val fetcher = FakeFetcher(
                fileBytes,
                throwIo = mapOf(1 to IOException("No space left on device")),
            )
            val journal = SegmentJournal.fresh(fileBytes.size.toLong(), planSegments(fileBytes.size.toLong(), 4))
            val outcome = engine(fetcher).download("https://host.test/file", temp, journal) { _, _ -> }
            assertTrue("a full disk must fail, not end partial: $outcome", outcome is SegmentedOutcome.Failed)
            val failed = outcome as SegmentedOutcome.Failed
            assertEquals(DeviceDownloadErrorKind.SAVE_FAILED, failed.kind)
            // The finished segments' bytes and journal stay — a retry after
            // freeing space resumes from them, it does not start over.
            assertEquals(listOf(1), failed.journal.missingIndices())
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun `a plain io failure is still a missing segment, not a save failure`() = runBlocking {
        val dir = tempDir()
        try {
            val temp = File(dir, "out.tmp")
            val fetcher = FakeFetcher(
                fileBytes,
                throwIo = mapOf(2 to IOException("socket closed")),
            )
            val journal = SegmentJournal.fresh(fileBytes.size.toLong(), planSegments(fileBytes.size.toLong(), 4))
            val outcome = engine(fetcher).download("https://host.test/file", temp, journal) { _, _ -> }
            assertTrue("a network io failure must end partial: $outcome", outcome is SegmentedOutcome.Partial)
            assertEquals(listOf(2), (outcome as SegmentedOutcome.Partial).missingSegments)
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun `resume never re-fetches a finished segment`() = runBlocking {
        val dir = tempDir()
        try {
            val temp = File(dir, "out.tmp")
            val ranges = planSegments(fileBytes.size.toLong(), 4)
            // Segment 0 already on disk, journaled done.
            temp.parentFile?.mkdirs()
            java.io.RandomAccessFile(temp, "rw").use { raf ->
                raf.setLength(fileBytes.size.toLong())
                raf.seek(0)
                raf.write(fileBytes, 0, ranges[0].length.toInt())
            }
            val journal = SegmentJournal(
                fileBytes.size.toLong(),
                ranges.mapIndexed { i, range ->
                    if (i == 0) SegmentState(range, range.length, true)
                    else SegmentState(range, 0L, false)
                },
            )
            val fetcher = FakeFetcher(fileBytes)
            val outcome = engine(fetcher).download("https://host.test/file", temp, journal) { _, _ -> }
            assertTrue(outcome is SegmentedOutcome.Complete)
            assertFalse(fetcher.fetchedIndices.contains(0))
            assertEquals(fileBytes.toList(), temp.readBytes().toList())
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun `a host without range support falls back to the single connection`() = runBlocking {
        val dir = tempDir()
        try {
            val temp = File(dir, "out.tmp")
            val fetcher = FakeFetcher(fileBytes, rangeSupported = false)
            val journal = SegmentJournal.fresh(fileBytes.size.toLong(), planSegments(fileBytes.size.toLong(), 4))
            val outcome = engine(fetcher).download("https://host.test/file", temp, journal) { _, _ -> }
            assertTrue(outcome is SegmentedOutcome.FallbackToSingle)
            assertTrue(fetcher.fetchedIndices.isEmpty())
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun `a journal for a different file size is refused, never stitched`() = runBlocking {
        val dir = tempDir()
        try {
            val temp = File(dir, "out.tmp")
            val fetcher = FakeFetcher(fileBytes)
            val stale = SegmentJournal.fresh(500, planSegments(500, 4))
            val outcome = engine(fetcher).download("https://host.test/file", temp, stale) { _, _ -> }
            assertTrue(outcome is SegmentedOutcome.Failed)
        } finally {
            dir.deleteRecursively()
        }
    }

    // ── real OkHttp fetcher through an in-memory interceptor ─────────────────

    /** Serves [bytes] per Range header; scriptable per-path behaviour. */
    private class RangeClient(
        private val bytes: ByteArray,
        private val supportRange: Boolean = true,
        private val forbidden: Boolean = false,
        // 3 Dec 2026 (inventory 1-18): when true, the 206 still serves the
        // right slice but its Content-Range names a range no segment ever
        // asks for ("bytes 0-99") — the wrong-range case, isolated from
        // the body. The probe still parses the total after the slash, so
        // the probe succeeds and only the segment fetch is refused.
        private val wrongContentRange: Boolean = false,
    ) {
        val client: OkHttpClient = OkHttpClient.Builder()
            .addInterceptor { chain ->
                val request = chain.request()
                val range = request.header("Range")
                if (forbidden) {
                    return@addInterceptor Response.Builder()
                        .request(request).protocol(Protocol.HTTP_1_1).code(403)
                        .message("Forbidden")
                        .body(ByteArray(0).toResponseBody(null))
                        .build()
                }
                if (!supportRange || range == null) {
                    return@addInterceptor Response.Builder()
                        .request(request).protocol(Protocol.HTTP_1_1).code(200)
                        .message("OK")
                        .header("Content-Length", bytes.size.toString())
                        .header("Content-Type", "video/mp4")
                        .body(bytes.toResponseBody(null))
                        .build()
                }
                val wanted = range.removePrefix("bytes=").split("-")
                val start = wanted[0].toLong()
                val end = wanted[1].toLong()
                val slice = bytes.copyOfRange(start.toInt(), (end + 1).toInt())
                Response.Builder()
                    .request(request).protocol(Protocol.HTTP_1_1).code(206)
                    .message("Partial Content")
                    .header(
                        "Content-Range",
                        if (wrongContentRange) "bytes 0-99/${bytes.size}"
                        else "bytes $start-$end/${bytes.size}",
                    )
                    .header("Content-Type", "video/mp4")
                    .body(slice.toResponseBody(null))
                    .build()
            }
            .build()
    }

    @Test
    fun `real fetcher probes 206 and fetches a segment slice`() = runBlocking {
        val fetcher = OkHttpSegmentFetcher(RangeClient(fileBytes).client)
        val probe = fetcher.probe("https://host.test/file")
        assertTrue(probe.rangeSupported)
        assertEquals(fileBytes.size.toLong(), probe.totalBytes)
        assertEquals("video/mp4", probe.contentType)
        val dir = tempDir()
        try {
            val temp = File(dir, "out.tmp")
            java.io.RandomAccessFile(temp, "rw").use { it.setLength(fileBytes.size.toLong()) }
            val range = SegmentRange(1, 250, 500)
            val written = fetcher.fetch("https://host.test/file", range, 0) { _, _, _ -> }
            assertEquals(250L, written)
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun `real fetcher reports no range support on a 200 probe`() = runBlocking {
        val fetcher = OkHttpSegmentFetcher(RangeClient(fileBytes, supportRange = false).client)
        val probe = fetcher.probe("https://host.test/file")
        assertFalse(probe.rangeSupported)
        assertEquals(fileBytes.size.toLong(), probe.totalBytes)
    }

    @Test
    fun `a 403 anywhere in the segmented path falls back to one connection`() = runBlocking {
        val dir = tempDir()
        try {
            val temp = File(dir, "out.tmp")
            val fetcher = OkHttpSegmentFetcher(RangeClient(fileBytes, forbidden = true).client)
            val journal = SegmentJournal.fresh(fileBytes.size.toLong(), planSegments(fileBytes.size.toLong(), 4))
            val outcome = engine(fetcher).download("https://host.test/file", temp, journal) { _, _ -> }
            assertTrue(outcome is SegmentedOutcome.FallbackToSingle)
        } finally {
            dir.deleteRecursively()
        }
    }

    // ── Content-Range validation (3 Dec 2026, inventory 1-18) ──────────

    @Test
    fun `a 206 whose Content-Range does not match the requested range ends partial never complete`() = runBlocking {
        // The host serves the right slice but lies about which bytes it
        // is — a stale proxy serving from byte 0 would otherwise poison
        // the merged file while the byte counts still add up. Every
        // segment is retried (backoff is 0 in tests) then declared
        // missing, so the download ends Partial with nothing stitched.
        val dir = tempDir()
        try {
            val temp = File(dir, "out.tmp")
            val fetcher = OkHttpSegmentFetcher(RangeClient(fileBytes, wrongContentRange = true).client)
            val journal = SegmentJournal.fresh(fileBytes.size.toLong(), planSegments(fileBytes.size.toLong(), 4))
            val outcome = engine(fetcher).download("https://host.test/file", temp, journal) { _, _ -> }
            assertTrue("a wrong Content-Range must never complete", outcome is SegmentedOutcome.Partial)
            val partial = outcome as SegmentedOutcome.Partial
            assertEquals(listOf(0, 1, 2, 3), partial.missingSegments)
            assertEquals(0L, partial.journal.bytesDownloaded())
            assertFalse("no wrong bytes may be stitched in", temp.readBytes().contentEquals(fileBytes))
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun `a 206 whose Content-Range matches the requested range completes through the real fetcher`() = runBlocking {
        val dir = tempDir()
        try {
            val temp = File(dir, "out.tmp")
            val fetcher = OkHttpSegmentFetcher(RangeClient(fileBytes).client)
            val journal = SegmentJournal.fresh(fileBytes.size.toLong(), planSegments(fileBytes.size.toLong(), 4))
            val outcome = engine(fetcher).download("https://host.test/file", temp, journal) { _, _ -> }
            assertTrue(outcome is SegmentedOutcome.Complete)
            assertEquals(fileBytes.toList(), temp.readBytes().toList())
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun `contentRangeMatchesRange only accepts the exact requested range`() {
        assertTrue(contentRangeMatchesRange("bytes 250-499/1048576", 250, 499))
        assertTrue(contentRangeMatchesRange("bytes 0-0/1048576", 0, 0))
        // A different total is the probe's job, not the fetch's — the
        // range still matches.
        assertTrue(contentRangeMatchesRange("bytes 250-499/999999", 250, 499))
        assertFalse(contentRangeMatchesRange("bytes 0-99/1048576", 250, 499))
        assertFalse(contentRangeMatchesRange("bytes 250-498/1048576", 250, 499))
        assertFalse(contentRangeMatchesRange("bytes 251-499/1048576", 250, 499))
        assertFalse(contentRangeMatchesRange(null, 250, 499))
        assertFalse(contentRangeMatchesRange("", 250, 499))
        assertFalse(contentRangeMatchesRange("bytes */1048576", 250, 499))
        assertFalse(contentRangeMatchesRange("bytes 250-499", 250, 499))
        assertFalse(contentRangeMatchesRange("garbage", 250, 499))
    }

    // ── pause actually pauses (3 Dec 2026, Doraemon) ───────────────────

    @Test
    fun `executeCancellable cancels the call when the coroutine is cancelled`() = runBlocking {
        // A stalled socket: execute() blocks until the call is cancelled.
        val started = CountDownLatch(1)
        val call = object : Call {
            @Volatile
            var cancelled = false

            override fun request(): Request =
                Request.Builder().url("https://host.test/file").build()

            override fun execute(): Response {
                started.countDown()
                while (!cancelled) Thread.sleep(10)
                throw IOException("Canceled")
            }

            override fun enqueue(responseCallback: Callback) =
                throw UnsupportedOperationException()

            override fun cancel() {
                cancelled = true
            }

            override fun isExecuted() = true
            override fun isCanceled() = cancelled
            override fun timeout() = Timeout.NONE
            override fun clone(): Call = this
        }
        // The blocking execute runs on an IO thread — on the test thread
        // it would deadlock runBlocking before the cancel ever runs.
        val deferred = async(Dispatchers.IO) { call.executeCancellable() }
        assertTrue(started.await(5, TimeUnit.SECONDS))

        deferred.cancel()
        try {
            deferred.await()
            fail("a cancelled call must surface as CancellationException")
        } catch (e: CancellationException) {
            assertFalse(e is TimeoutCancellationException)
        }
        assertTrue(call.isCanceled())
    }

    @Test
    fun `a pause cancels the in-flight segment fetch and no further bytes are read`() = runBlocking {
        // The body blocks on its first read until released — a stalled
        // socket — and throws when the call is cancelled, the way a real
        // socket read throws on Call.cancel().
        val started = CountDownLatch(1)
        val released = CountDownLatch(1)
        val bytes = ByteArray(1024) { (it % 251).toByte() }
        // Declared before the client: the fake body polls this — the
        // call the fetcher tracked, the one the service's pause
        // cancels — not the interceptor chain's copy, whose identity
        // is OkHttp-internal.
        val tracked = AtomicReference<Call?>()
        val client = OkHttpClient.Builder().addInterceptor { chain ->
            val body = object : ResponseBody() {
                override fun contentType() = "video/mp4".toMediaType()
                override fun contentLength() = bytes.size.toLong()
                override fun source(): BufferedSource {
                    val source = object : Source {
                        private var served = false
                        override fun read(sink: Buffer, byteCount: Long): Long {
                            started.countDown()
                            while (!released.await(50, TimeUnit.MILLISECONDS)) {
                                if (tracked.get()?.isCanceled() == true) throw IOException("Canceled")
                            }
                            if (served) return -1
                            served = true
                            sink.write(bytes)
                            return bytes.size.toLong()
                        }

                        override fun timeout() = Timeout.NONE
                        override fun close() {}
                    }
                    return source.buffer()
                }
            }
            Response.Builder()
                .request(chain.request()).protocol(Protocol.HTTP_1_1).code(206)
                .message("Partial Content")
                .header("Content-Range", "bytes 0-1023/1024")
                .header("Content-Type", "video/mp4")
                .body(body)
                .build()
        }.build()
        // G1: the tracker is passed by name — a trailing lambda would
        // bind to the last constructor parameter (headers), not the tracker.
        val fetcher = OkHttpSegmentFetcher(
            client,
            callTracker = { call, active ->
                if (active) tracked.set(call)
            },
        )
        var written = 0L
        // The fetch's terminal state, captured by the coroutine
        // itself: asserting on this — not on job.join() timing — is
        // what makes the test deterministic (the Q19 lesson:
        // join/timing pins are unobservable under a test executor).
        val outcome = AtomicReference<Result<Long>?>(null)
        val done = CountDownLatch(1)
        // IO, not the runBlocking event loop: the test thread blocks in
        // started.await() below, and an undispatched child on the same
        // event loop could never start until that await timed out.
        val job = launch(Dispatchers.IO) {
            try {
                val result = fetcher.fetch("https://host.test/file", SegmentRange(0, 0, 1024), 0) { _, _, length ->
                    written += length
                }
                outcome.set(Result.success(result))
            } catch (e: Throwable) {
                outcome.set(Result.failure(e))
            } finally {
                done.countDown()
            }
        }
        assertTrue(started.await(5, TimeUnit.SECONDS))
        assertNotNull(tracked.get())

        // The pause, exactly as the service's pause handler does it:
        // cancel the in-flight call, then cancel the job.
        tracked.get()?.cancel()
        job.cancel()
        assertTrue("the fetch must terminate after a pause", done.await(5, TimeUnit.SECONDS))
        val result = outcome.get()
        assertNotNull("the fetch must record an outcome", result)
        val failure = result!!.exceptionOrNull()
        assertNotNull("a paused fetch must end cancelled, not complete", failure)
        assertTrue(
            "a paused fetch must end with CancellationException, not ${failure?.javaClass?.simpleName}",
            failure is CancellationException,
        )
        assertFalse(failure is TimeoutCancellationException)
        assertTrue(job.isCancelled)
        assertTrue(tracked.get()?.isCanceled() == true)
        assertEquals(0L, written)
    }
}
