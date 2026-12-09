package com.raddstream.app.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * JVM tests for the wiring seam — the code that turns what Media3 reports into what the
 * four policy classes consume. The policies have their own suites; these cover the parts
 * only the seam is responsible for: the fire-once set it owns on the policy's behalf, the
 * rung bookkeeping it adds to the switcher, the 0..1 clamp the platform's contract demands,
 * and the caption that must never overstate what was applied.
 */
class PlayerPolicyBridgeTest {

    // ── audio language: preferred pick + cycle ─────────────────────────────────

    private val dualAudio = listOf(
        AudioTrackRow(id = "g0-t0", language = "en", label = "English"),
        AudioTrackRow(id = "g0-t1", language = "hin", label = "Hindi"),
    )

    @Test
    fun `preference matches across ISO-639 spellings`() {
        // The user typed the 2-letter form, the muxer wrote the 3-letter one.
        assertEquals("g0-t1", AudioTrackPolicy.pickPreferred(dualAudio, "hi"))
        assertEquals("g0-t1", AudioTrackPolicy.pickPreferred(dualAudio, "Hindi"))
    }

    @Test
    fun `a satisfied preference is not a re-selection`() {
        val already = listOf(
            AudioTrackRow(id = "g0-t0", language = "eng"),
            AudioTrackRow(id = "g0-t1", language = "hin", selected = true),
        )
        assertNull(AudioTrackPolicy.pickPreferred(already, "hi"))
    }

    @Test
    fun `an unmatched preference leaves the player alone`() {
        assertNull(AudioTrackPolicy.pickPreferred(dualAudio, "ta"))
        assertNull(AudioTrackPolicy.pickPreferred(emptyList(), "hi"))
        assertNull(AudioTrackPolicy.pickPreferred(dualAudio, null))
    }

    @Test
    fun `no preference means no forced override`() {
        assertNull(AudioTrackPolicy.pickPreferred(dualAudio, "  ", null))
    }

    @Test
    fun `cycle walks only supported tracks and wraps`() {
        val three = listOf(
            AudioTrackRow(id = "a", language = "eng"),
            AudioTrackRow(id = "b", language = "hin", supported = false),
            AudioTrackRow(id = "c", language = "jpn"),
        )
        assertEquals("c", AudioTrackPolicy.nextInCycle(three, "a"))
        assertEquals("a", AudioTrackPolicy.nextInCycle(three, "c"))
        // With one decodable track there is nothing to cycle to, and the row must say so.
        assertNull(AudioTrackPolicy.nextInCycle(listOf(AudioTrackRow(id = "a")), null))
        assertFalse(AudioTrackPolicy.canCycle(listOf(AudioTrackRow(id = "a"))))
        assertTrue(AudioTrackPolicy.canCycle(dualAudio))
    }

    @Test
    fun `language names are shown in the viewer words`() {
        assertEquals("Hindi", AudioTrackPolicy.nameFor("hi"))
        assertEquals("Hindi", AudioTrackPolicy.nameFor("HIN"))
        assertNull(AudioTrackPolicy.nameFor("und"))
    }

    @Test
    fun `the selector is handed the standing preference as a BCP-47 tag`() {
        // B2 (player-universality): the tag the ViewModel writes into the
        // controller's track-selection parameters — the same preference
        // the pick above applies, in the form Media3's selector reads.
        assertEquals("hi", AudioTrackPolicy.preferredAudioLanguageTag("Hindi"))
        assertEquals("hi", AudioTrackPolicy.preferredAudioLanguageTag("hin"))
        assertEquals("en", AudioTrackPolicy.preferredAudioLanguageTag("English"))
        assertEquals("ru", AudioTrackPolicy.preferredAudioLanguageTag("ru"))
        // No standing preference: the selector keeps its own pick.
        assertNull(AudioTrackPolicy.preferredAudioLanguageTag(null))
        assertNull(AudioTrackPolicy.preferredAudioLanguageTag("Player default"))
        assertNull(AudioTrackPolicy.preferredAudioLanguageTag("und"))
    }

    // ── binge: the fire-once set the caller owns ───────────────────────────────

    private fun lateSeriesTick(handle: String?) =
        BingePreloadState(positionMs = 900_000L, durationMs = 1_000_000L, isSeries = true, nextEpisodeHandle = handle)

    @Test
    fun `a prefetch request is issued exactly once per handle`() {
        val planner = BingePrefetchPlanner()
        val first = planner.tick(900_000L, 1_000_000L, true, "next-handle")
        assertTrue(first is BingePreloadDecision.PrefetchNextHead)
        assertEquals("next-handle", (first as BingePreloadDecision.PrefetchNextHead).handle)
        // The same progress tick is re-delivered hundreds of times; none may re-ask.
        repeat(50) {
            val again = planner.tick(900_100L, 1_000_000L, true, "next-handle")
            assertEquals(BingePreloadDecision.Idle(BingeSkipReason.ALREADY_REQUESTED), again)
        }
        assertEquals(setOf("next-handle"), planner.alreadyRequested())
    }

    @Test
    fun `a new episode re-arms the planner`() {
        val planner = BingePrefetchPlanner()
        planner.tick(900_000L, 1_000_000L, true, "ep-2")
        planner.reset()
        assertTrue(planner.alreadyRequested().isEmpty())
        val second = planner.tick(900_000L, 1_000_000L, true, "ep-3")
        assertEquals("ep-3", (second as BingePreloadDecision.PrefetchNextHead).handle)
    }

    @Test
    fun `nothing is asked before the threshold or without a handle`() {
        val planner = BingePrefetchPlanner()
        assertEquals(
            BingePreloadDecision.Idle(BingeSkipReason.BEFORE_THRESHOLD),
            planner.tick(100_000L, 1_000_000L, true, "next-handle"),
        )
        // A packed file has no second handle: the policy must not be handed an empty one.
        assertEquals(
            BingePreloadDecision.Idle(BingeSkipReason.NO_NEXT_HANDLE),
            planner.tick(900_000L, 1_000_000L, true, null),
        )
        assertTrue(planner.alreadyRequested().isEmpty())
    }

    @Test
    fun `the requested head respects the brand byte budget`() {
        val decision = BingePrefetchPlanner().tick(900_000L, 1_000_000L, true, "h")
            as BingePreloadDecision.PrefetchNextHead
        assertTrue(decision.headBytes > 0L)
        assertTrue(decision.headBytes <= com.raddstream.app.brand.Brand.aheadFetchMaxBytesPerPass)
    }

    // ── auto quality: rungs the switcher does not know about ───────────────────

    private val fiveRungs = listOf(
        LadderRung("2160p", "h-4k"),
        LadderRung("1080p", "h-1080"),
        LadderRung("720p", "h-720"),
        LadderRung("480p", "h-480"),
        LadderRung("sd", "h-sd"),
    )

    /** Mirrors PlaybackService.AUTO_QUALITY_TICK_MS: one Auto decision per tick. */
    private val tickMs = 2_000L

    @Test
    fun `auto is unarmed without a ladder to move along`() {
        val oneRung = AutoQualityDirector()
        oneRung.configure(listOf(LadderRung("1080p", "h-1080")), "1080p", auto = true)
        assertFalse(oneRung.isEnabled())
        assertFalse(oneRung.push(1_000_000L, 1_000L, 0L))
        // A single rung is still the rung being reported, so the label is never a lie.
        assertEquals("1080p", oneRung.targetBand())

        val manual = AutoQualityDirector()
        manual.configure(fiveRungs, "720p", auto = false)
        assertFalse(manual.isEnabled())
        assertEquals("720p", manual.targetBand())
        assertFalse(manual.push(1_000_000L, 1_000L, 0L))
    }

    @Test
    fun `a single rung ladder is still auto on, a manual choice is not`() {
        // G5 (9 Dec 2026): isEnabled is false for one rung either way — it
        // gates movement, not ownership. The start swap reads isAuto: a
        // one-rung Auto ladder must still swap the bundle onto its rung,
        // while a tapped rung must never take the swap path.
        val oneRung = AutoQualityDirector()
        oneRung.configure(listOf(LadderRung("1080p", "h-1080")), "1080p", auto = true)
        assertTrue(oneRung.isAuto())
        assertEquals("1080p", oneRung.currentBand)

        val manual = AutoQualityDirector()
        manual.configure(listOf(LadderRung("1080p", "h-1080")), "1080p", auto = false)
        assertFalse(manual.isAuto())
        assertEquals("1080p", manual.currentBand)

        val moving = AutoQualityDirector()
        moving.configure(fiveRungs, "720p", auto = true)
        assertTrue(moving.isAuto())
        assertTrue(moving.isEnabled())
    }

    @Test
    fun `configure drops rungs that have no handle of ours`() {
        val director = AutoQualityDirector()
        director.configure(
            listOf(LadderRung("1080p", ""), LadderRung("", "x"), LadderRung("720p", "h-720"), LadderRung("480p", "h-480")),
            "720p",
            auto = true,
        )
        // Auto default (8 Dec 2026): Auto arms on the requested start band
        // (720p) when it is usable — the dropped-rung assertion below is the
        // point of the test, and the arming no longer falls to the cheapest rung.
        assertEquals("720p", director.currentBand)
        assertTrue(director.isEnabled())
        assertNull(director.handleFor("1080p"))
        assertEquals("h-480", director.handleFor("480p"))
    }

    @Test
    fun `a sustained slow link steps the rung down after confirmation`() {
        val director = AutoQualityDirector()
        director.configure(fiveRungs, "1080p", auto = true)
        // Auto default arms on the requested band (1080p) — no markPlaying
        // correction is needed before the slow chain matters.
        assertEquals("1080p", director.currentBand)
        // 100 KB in 1 s = 800 kbps: cannot feed 1080p's 6 Mbps rung at all.
        director.push(100_000L, 1_000L, 0L)
        assertEquals("1080p", director.targetBand())
        assertTrue(director.estimateBps > 0L)
        // One bad interval changes nothing; the hysteresis needs confirmed samples.
        repeat(4) { director.push(100_000L, 1_000L, 0L) }
        assertEquals("1080p", director.targetBand())
        director.push(100_000L, 1_000L, 0L)
        assertEquals("sd", director.targetBand())
        assertEquals("h-sd", director.handleFor(director.currentBand))
    }

    @Test
    fun `a fast link climbs toward the best rung offered`() {
        val director = AutoQualityDirector()
        director.configure(fiveRungs, "720p", auto = true)
        director.push(1_000_000L, 1_000L, 0L) // 8 Mbps
        assertEquals("1080p", director.targetBand())
        director.push(4_000_000L, 1_000L, 0L) // 32 Mbps, smoothed upward
        assertNotNull(director.targetBand())
    }

    // ── auto quality: bandwidth-meter fallback sample (A4) ──────────────────

    @Test
    fun `a fallback estimate feeds only after a quiet tick`() {
        val director = AutoQualityDirector()
        director.configure(fiveRungs, "1080p", auto = true)
        // A real load sample at t=0: the meter estimate is refused inside the tick.
        assertTrue(director.push(1_000_000L, 1_000L, 0L)) // 8 Mbps
        assertFalse(director.pushFallbackEstimate(4_000_000L, 1_000L, tickMs))
        assertEquals(8_000_000L, director.estimateBps)
        // One tick later with no new load, the same estimate feeds as a fallback.
        assertTrue(director.pushFallbackEstimate(4_000_000L, 2_000L, tickMs))
        assertTrue(director.estimateBps < 8_000_000L)
    }

    @Test
    fun `a real load sample always takes precedence over the fallback`() {
        val director = AutoQualityDirector()
        director.configure(fiveRungs, "1080p", auto = true)
        director.push(1_000_000L, 1_000L, 0L) // 8 Mbps at t=0
        // A real sample lands at t=1500 — the fallback at t=2000 is still inside
        // the quiet window measured from the LATEST real sample, not the first.
        director.push(1_000_000L, 1_000L, 1_500L)
        assertFalse(director.pushFallbackEstimate(4_000_000L, 2_000L, tickMs))
        assertEquals(8_000_000L, director.estimateBps)
        // And a refused real sample does not refresh the clock: a 0-byte load is
        // no evidence, so the fallback is due once the last ACCEPTED sample ages out.
        assertFalse(director.push(0L, 1_000L, 3_000L))
        assertTrue(director.pushFallbackEstimate(4_000_000L, 3_500L, tickMs))
    }

    @Test
    fun `quiet ticks on a slow meter estimate step the rung down`() {
        val director = AutoQualityDirector()
        director.configure(fiveRungs, "1080p", auto = true)
        // Warm the estimate with real loads at 8 Mbps, then the loads stop —
        // a fully-buffered progressive file — while the meter still reports 4 Mbps.
        repeat(4) { director.push(1_000_000L, 1_000L, 0L) }
        assertEquals("1080p", director.targetBand())
        // Eight quiet ticks of the 4 Mbps fallback: below 1080p's 6 Mbps * 0.8,
        // above 720p's 3 Mbps * 0.8. The smoothed estimate crosses the down
        // threshold on the fourth tick and the switcher's own confirmation
        // window is met on the eighth — exactly one rung down, and no further.
        var nowMs = 0L
        repeat(8) {
            nowMs += tickMs
            assertTrue(director.pushFallbackEstimate(4_000_000L, nowMs, tickMs))
        }
        assertEquals("720p", director.targetBand())
    }

    @Test
    fun `a fallback estimate never feeds while Auto is unarmed`() {
        val manual = AutoQualityDirector()
        manual.configure(fiveRungs, "720p", auto = false)
        assertFalse(manual.pushFallbackEstimate(4_000_000L, 10_000L, tickMs))
        val oneRung = AutoQualityDirector()
        oneRung.configure(listOf(LadderRung("1080p", "h-1080")), "1080p", auto = true)
        assertFalse(oneRung.pushFallbackEstimate(4_000_000L, 10_000L, tickMs))
    }

    @Test
    fun `a re-arm clears the real-sample clock for the new title`() {
        val director = AutoQualityDirector()
        director.configure(fiveRungs, "1080p", auto = true)
        director.push(1_000_000L, 1_000L, 0L)
        assertFalse(director.pushFallbackEstimate(4_000_000L, 1_000L, tickMs))
        director.configure(fiveRungs, "1080p", auto = true)
        // No real sample has landed for the new title yet: the fallback is due.
        assertTrue(director.pushFallbackEstimate(4_000_000L, 10_000L, tickMs))
    }

    @Test
    fun `markPlaying corrects the rung without discarding the measurements`() {
        val director = AutoQualityDirector()
        director.configure(fiveRungs, "1080p", auto = true)
        director.push(500_000L, 1_000L, 0L)
        director.markPlaying("480p")
        assertEquals("480p", director.currentBand)
        // An unknown band must not strand the director on a rung the ladder does not offer.
        director.markPlaying("8k")
        assertEquals("480p", director.currentBand)
        assertTrue(director.estimateBps > 0L)
    }

    @Test
    fun `configure resets the throughput picture of the previous title`() {
        val director = AutoQualityDirector()
        director.configure(fiveRungs, "1080p", auto = true)
        director.push(100_000L, 1_000L, 0L)
        assertTrue(director.estimateBps > 0L)
        director.configure(fiveRungs, "2160p", auto = true)
        assertEquals(0L, director.estimateBps)
        assertEquals(0, director.sampleCount)
        // Auto default (8 Dec 2026): Auto arms on the requested band, not the
        // cheapest rung — the re-arm after a title change re-arms there too.
        assertEquals("2160p", director.currentBand)
    }

    @Test
    fun `a hot phone never climbs past the thermal cap`() {
        val director = AutoQualityDirector()
        director.configure(fiveRungs, "720p", auto = true)
        assertEquals("720p", director.currentBand)
        director.push(4_000_000L, 1_000L, 0L) // 32 Mbps — fast enough for the top rung.
        director.thermalStatus = ThermalStatus.SEVERE
        assertEquals("480p", director.targetBand())
        director.thermalStatus = ThermalStatus.MODERATE
        assertEquals("720p", director.targetBand())
        director.thermalStatus = ThermalStatus.NONE
        assertEquals("1080p", director.targetBand())
    }

    @Test
    fun `the thermal cap never forces a step down on its own`() {
        val director = AutoQualityDirector()
        director.configure(fiveRungs, "720p", auto = true)
        director.markPlaying("1080p")
        director.thermalStatus = ThermalStatus.SEVERE
        // No samples yet: the pick holds the current rung, and the cap only refuses a
        // climb — playback stays on 1080p until the switcher itself steps down.
        assertEquals("1080p", director.targetBand())
    }

    // ── audio boost: the 0..1 contract and the honest caption ──────────────────

    @Test
    fun `boost multiplies the user volume and stops at the player ceiling`() {
        // Headroom below the ceiling is a real increase.
        assertEquals(0.9f, AudioBoostUi.effectivePlayerGain(1.5f, 0.6f), 1e-4f)
        // At the ceiling only the part up to 1.0 applies — never more.
        assertEquals(1f, AudioBoostUi.effectivePlayerGain(1.5f, 1f), 1e-4f)
        assertEquals(1f, AudioBoostUi.effectivePlayerGain(AudioBoost.MAX, 1f), 1e-4f)
        assertEquals(1f, AudioBoostUi.effectivePlayerGain(3f, 1f), 1e-4f)
        // Below unity the level is just attenuation, and 1.0 changes nothing.
        assertEquals(0.5f, AudioBoostUi.effectivePlayerGain(1f, 0.5f), 1e-4f)
        assertEquals(0.5f, AudioBoostUi.effectivePlayerGain(0.5f, 1f), 1e-4f)
    }

    @Test
    fun `poisoned numbers collapse to a legal value instead of reaching the player`() {
        assertEquals(1f, AudioBoostUi.effectivePlayerGain(Float.NaN, 1f), 1e-4f)
        assertEquals(1f, AudioBoostUi.effectivePlayerGain(1f, Float.NaN), 1e-4f)
        assertEquals(1f, AudioBoostUi.effectivePlayerGain(Float.POSITIVE_INFINITY, 1f), 1e-4f)
        assertEquals(1f, AudioBoostUi.effectivePlayerGain(1f, Float.POSITIVE_INFINITY), 1e-4f)
        assertEquals(0f, AudioBoostUi.effectivePlayerGain(2f, -3f), 1e-4f)
        val product = AudioBoostUi.effectivePlayerGain(Float.NaN, Float.NaN)
        assertTrue(product in 0f..1f)
    }

    @Test
    fun `the caption states the applied percent, in full, past the player ceiling`() {
        assertEquals("Volume 100%", AudioBoostUi.honestSummary(1f, 1f))
        assertEquals("Volume 60%", AudioBoostUi.honestSummary(0.6f, 1f))

        // Below the ceiling, just the percent — no "Requested" and no
        // explanation of a mechanism the viewer cannot act on.
        assertEquals("Volume 90%", AudioBoostUi.honestSummary(1.5f, 0.6f))

        // MX idea #8: past the ceiling the caption states the applied
        // total — the software gain stage applies the excess the player
        // cannot, so there is no ceiling sentence left to say.
        assertEquals("Volume 150%", AudioBoostUi.honestSummary(1.5f, 1f))
        assertEquals("Volume 200%", AudioBoostUi.honestSummary(2f, 1f))
        val applied = AudioBoostUi.honestSummary(1.5f, 1f)
        assertFalse(applied, applied.contains("Louder than the player can play"))
        assertFalse(applied, applied.contains("turn up your device volume"))
        assertFalse(applied, applied.contains("Requested"))
        assertFalse(applied, applied.contains("no software gain"))
        assertEquals(90, AudioBoostUi.appliedPercent(1.5f, 0.6f))
        assertEquals(100, AudioBoostUi.appliedPercent(2f, 1f))
        assertEquals(150, AudioBoostUi.appliedTotalPercent(1.5f, 1f))
        assertEquals(200, AudioBoostUi.appliedTotalPercent(2f, 1f))
    }

    @Test
    fun `this build declares a software gain stage`() {
        // The caption's honesty rests on this flag: the enhancement
        // processor applies the excess above unity, so the 0..2 model is
        // applied in full. If the stage is ever removed, this test is the
        // place that has to change on purpose.
        assertTrue(AudioBoostUi.SOFTWARE_GAIN_AVAILABLE)
    }

    // ── Salaar (2026-11-12): step down one rung on a gate refusal ───────────

    @Test
    fun `lowerRungThan steps exactly one rung below the given band`() {
        val director = AutoQualityDirector()
        director.configure(fiveRungs, "2160p", auto = true)

        assertEquals("1080p", director.lowerRungThan("2160p")?.band)
        assertEquals("720p", director.lowerRungThan("1080p")?.band)
        assertEquals("480p", director.lowerRungThan("720p")?.band)
        assertEquals("sd", director.lowerRungThan("480p")?.band)
    }

    @Test
    fun `lowerRungThan is null at the bottom and without a band`() {
        val director = AutoQualityDirector()
        director.configure(fiveRungs, "2160p", auto = true)

        assertNull(director.lowerRungThan("sd"))
        assertNull(director.lowerRungThan(null))
    }

    @Test
    fun `lowerRungThan treats an unknown band as 720p`() {
        // AdaptiveQualitySwitcher.nominalBitrateFor maps an unknown band to the
        // 720p bitrate, so the rung below it is 480p — the same contract the
        // throughput ladder already relies on.
        val director = AutoQualityDirector()
        director.configure(fiveRungs, "2160p", auto = true)

        assertEquals("480p", director.lowerRungThan("360p")?.band)
    }

    @Test
    fun `lowerRungThan is null with no ladder to move along`() {
        val director = AutoQualityDirector()
        director.configure(emptyList(), null, auto = true)

        assertNull(director.lowerRungThan("2160p"))
    }

    // ── Auto default (8 Dec 2026): stall step-down, one way ─────────────

    @Test
    fun `two stalls step down one rung and a single stall does not`() {
        val director = AutoQualityDirector()
        director.configure(fiveRungs, "1080p", auto = true)

        // One stall: nothing is due — a hiccup must not drop quality.
        director.noteBufferingStarted(0L)
        director.noteBufferingEnded(5_000L)
        assertNull(director.stallStepDownTarget())
        assertEquals("1080p", director.currentBand)

        // Second stall inside the window: one rung down, 1080p to 720p.
        director.noteBufferingStarted(10_000L)
        director.noteBufferingEnded(15_000L)
        assertEquals("720p", director.stallStepDownTarget())
        // One step costs one read.
        assertNull(director.stallStepDownTarget())
    }

    @Test
    fun `after a stall step-down Auto never climbs back above it in the session`() {
        val director = AutoQualityDirector()
        director.configure(fiveRungs, "1080p", auto = true)
        director.noteBufferingStarted(0L)
        director.noteBufferingEnded(5_000L)
        director.noteBufferingStarted(10_000L)
        director.noteBufferingEnded(15_000L)
        assertEquals("720p", director.stallStepDownTarget())
        director.markPlaying("720p")

        // A fast link now: 32 Mbps could feed the top rung, but the ceiling
        // holds Auto at the rung it dropped to — no yo-yo.
        director.push(4_000_000L, 1_000L, 0L)
        assertEquals("720p", director.targetBand())
        director.push(4_000_000L, 1_000L, 0L)
        assertEquals("720p", director.targetBand())
    }

    @Test
    fun `repeated stalls keep stepping down, one rung per pair, to the floor`() {
        val director = AutoQualityDirector()
        director.configure(fiveRungs, "720p", auto = true)

        fun stallPair(atMs: Long) {
            director.noteBufferingStarted(atMs)
            director.noteBufferingEnded(atMs + 5_000L)
            director.noteBufferingStarted(atMs + 10_000L)
            director.noteBufferingEnded(atMs + 15_000L)
        }

        stallPair(0L)
        assertEquals("480p", director.stallStepDownTarget())
        director.markPlaying("480p")
        stallPair(30_000L)
        assertEquals("sd", director.stallStepDownTarget())
        director.markPlaying("sd")
        // At the floor there is nothing below to step to.
        stallPair(60_000L)
        assertNull(director.stallStepDownTarget())
        assertEquals("sd", director.currentBand)
    }

    @Test
    fun `a manual band never moves on a stall, and a re-arm clears the ceiling`() {
        val manual = AutoQualityDirector()
        manual.configure(fiveRungs, "1080p", auto = false)
        manual.noteBufferingStarted(0L)
        manual.noteBufferingEnded(5_000L)
        manual.noteBufferingStarted(10_000L)
        manual.noteBufferingEnded(15_000L)
        assertNull(manual.stallStepDownTarget())

        // A stall step-down, then a re-arm (new title): the ceiling is gone
        // and a fast link may climb from the new start again.
        val director = AutoQualityDirector()
        director.configure(fiveRungs, "1080p", auto = true)
        director.noteBufferingStarted(0L)
        director.noteBufferingEnded(5_000L)
        director.noteBufferingStarted(10_000L)
        director.noteBufferingEnded(15_000L)
        assertEquals("720p", director.stallStepDownTarget())
        director.configure(fiveRungs, "1080p", auto = true)
        director.push(4_000_000L, 1_000L, 0L)
        assertEquals("1080p", director.targetBand())
    }
}
