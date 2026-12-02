package com.raddstream.app.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The Auto ladder bundle (3 Dec 2026, Doraemon): one rendition per rung,
 * so the failover machine can walk the ladder rung by rung when a rung
 * stalls — instead of a single-rendition bundle whose only hop targets
 * are the tapped rung's own runner-ups.
 */
class AutoLadderBundleTest {

    private fun rung(
        band: String,
        streamId: String,
        backups: List<String> = emptyList(),
        sizeBytes: Long? = null,
        isHls: Boolean? = null,
    ) = LadderRung(
        band = band,
        streamId = streamId,
        backupHandles = backups,
        label = "$band label",
        sizeBytes = sizeBytes,
        isHls = isHls,
    )

    private fun playUrlFor(handle: String) =
        "https://catalog.example/api/v1/stream?id=$handle"

    @Test
    fun `one rendition per rung, tapped rung first, rest in staged order`() {
        val rungs = listOf(
            rung("1080p", "h-1080", backups = listOf("b-1")),
            rung("2160p", "h-4k"),
            rung("720p", "h-720", backups = listOf("b-2", "b-3")),
        )
        val bundle = PlaybackBundle.forAutoLadder("Doraemon", rungs, ::playUrlFor)

        assertEquals(listOf("h-1080", "h-4k", "h-720"), bundle.renditions.map { it.playback.streamId })
        assertEquals(listOf(1, 2, 3), bundle.renditions.map { it.rank })
        assertEquals(
            listOf(
                "https://catalog.example/api/v1/stream?id=h-1080",
                "https://catalog.example/api/v1/stream?id=h-4k",
                "https://catalog.example/api/v1/stream?id=h-720",
            ),
            bundle.renditions.map { it.playback.playUrl },
        )
    }

    @Test
    fun `each rendition carries its rung's runner-ups and print`() {
        val rungs = listOf(
            rung("1080p", "h-1080", backups = listOf("b-1"), sizeBytes = 1_500_000_000),
            rung("720p", "h-720", backups = listOf("b-2", "b-3"), sizeBytes = 997_000_000),
        )
        val bundle = PlaybackBundle.forAutoLadder("Doraemon", rungs, ::playUrlFor)

        val first = bundle.renditions[0]
        assertEquals(listOf("b-1"), first.playback.backupStreamIds)
        assertEquals("1080p", first.print.resolution)
        assertEquals(1_500_000_000L, first.print.sizeBytes)
        // A staged rung names no official print, so the bitrate class is
        // the standard one — the rung still names itself, not a title.
        assertEquals("1080p · Standard bitrate", first.print.qualityLine())

        val second = bundle.renditions[1]
        assertEquals(listOf("b-2", "b-3"), second.playback.backupStreamIds)
        assertEquals("720p", second.print.resolution)
        assertEquals(997_000_000L, second.print.sizeBytes)
    }

    @Test
    fun `an HLS rung keeps its staged protocol`() {
        val rungs = listOf(
            rung("720p", "h-720", isHls = true),
            rung("1080p", "h-1080", isHls = false),
        )
        val bundle = PlaybackBundle.forAutoLadder("Doraemon", rungs, ::playUrlFor)

        assertEquals("hls", bundle.renditions[0].playback.protocol)
        assertTrue(bundle.renditions[0].playback.isHls())
        assertTrue(bundle.renditions[1].playback.protocol != "hls")
    }

    @Test
    fun `a single rung builds a single rendition`() {
        val bundle = PlaybackBundle.forAutoLadder(
            "Doraemon",
            listOf(rung("720p", "h-720")),
            ::playUrlFor,
        )
        assertEquals(1, bundle.renditions.size)
        assertEquals("h-720", bundle.renditions.single().playback.streamId)
        assertTrue(bundle.renditions.single().playback.playUrl!!.contains("id=h-720"))
    }

    @Test
    fun `a stalled first rung advances the machine to the next rung`() {
        // The per-rung stall timer fires the same start failure the
        // watchdog fires — the machine must walk the ladder rung by rung,
        // not hand off after one rung. The first rung has no runner-ups
        // here, so the stall goes straight to the next rank.
        val bundle = PlaybackBundle.forAutoLadder(
            "Doraemon",
            listOf(
                rung("1080p", "h-1080"),
                rung("720p", "h-720"),
                rung("2160p", "h-4k"),
            ),
            ::playUrlFor,
        )
        val machine = FailoverStateMachine(
            bundle.renditions,
            PlaybackFailurePolicy(retrySame = 1, maxRanks = 3, backoffMs = 500),
        )
        assertEquals(0, machine.selectInitial())
        val advance = machine.onFailure(
            "rung stalled after 10 s with no first frame",
            beforeFirstFrame = true,
        )
        advance as FailoverDecision.Advance
        assertEquals(1, advance.index)
        assertEquals("h-720", bundle.renditions[advance.index].playback.streamId)
    }
}
