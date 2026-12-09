package com.raddstream.app.viewmodel

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * D4 (player universality, 9 Dec 2026): the preferred subtitle language never
 * reached Media3 — no `setPreferredTextLanguage` anywhere — so native tracks
 * started on the device-locale default until `applyPreferredSubtitleTrack`
 * corrected them after the tracks reported. The fix writes the stored
 * preference into the controller's track selection parameters in that same
 * function.
 *
 * The ViewModel's twelve injected deps have no fakes anywhere in the repo
 * and its controller binds a real service, so no JVM test can load a title
 * and watch the parameters change for real. What a JVM test CAN pin is the
 * wiring the fix depends on: the write must exist, it must read the same
 * stored preference the policy decision reads, it must run before the
 * empty-tracks return (a trackless file still gets the preference for the
 * next item), and it must be change-gated (rebuilding the parameters
 * re-runs selection). If any of those lines moves or is deleted, this test
 * goes red — that is the regression gate. End-to-end proof still needs a
 * device run; this test is the guard that the fix stays in the code.
 * The tag conversion itself is covered by [com.raddstream.app.player.AudioTrackMatcherTest].
 */
class PreferredSubtitleLanguageTest {

    @Test
    fun `applyPreferredSubtitleTrack writes the preferred text language into the controller`() {
        val body = applyPreferredSubtitleTrackBody()
        assertTrue(
            "applyPreferredSubtitleTrack must call setPreferredTextLanguage — " +
                "without it native tracks start on Media3's locale default",
            body.contains("setPreferredTextLanguage("),
        )
    }

    @Test
    fun `the written tag comes from the same stored preference the policy reads`() {
        val body = applyPreferredSubtitleTrackBody()
        assertTrue(
            "the tag must be converted from state.preferredSubtitleLanguage — " +
                "a second preference source would drift from the policy decision",
            body.contains("preferredTextLanguageTag(state.preferredSubtitleLanguage)"),
        )
        assertTrue(
            "the policy decision must still read the same stored preference",
            body.contains("SubtitleTrackPolicy.decide(state.subtitleTrackRows(), state.preferredSubtitleLanguage)"),
        )
    }

    @Test
    fun `the write runs before the empty-tracks return`() {
        val body = applyPreferredSubtitleTrackBody()
        val writeAt = body.indexOf("setPreferredTextLanguage(")
        val emptyAt = body.indexOf("subtitleTracks.isEmpty()")
        assertTrue("the write must exist in applyPreferredSubtitleTrack", writeAt >= 0)
        assertTrue("the empty-tracks return must exist in applyPreferredSubtitleTrack", emptyAt >= 0)
        assertTrue(
            "the write must precede the empty-tracks return — a file with no text " +
                "tracks must still leave the preference in the controller for the next item",
            writeAt < emptyAt,
        )
    }

    @Test
    fun `the write is change-gated so it does not rebuild parameters on every tracks report`() {
        val body = applyPreferredSubtitleTrackBody()
        assertTrue(
            "the write must compare against the current preferredTextLanguages first — " +
                "rebuilding the parameters re-runs selection",
            body.contains("c.trackSelectionParameters.preferredTextLanguages != listOfNotNull(textLanguage)"),
        )
    }

    @Test
    fun `exactly one preferred-text-language write exists, and it is the gated one`() {
        val source = File(VM_PATH).readText()
        assertEquals(
            "a second setPreferredTextLanguage anywhere in the file would be a second " +
                "write path that can disagree with the gated one",
            1,
            Regex("""setPreferredTextLanguage\(""").findAll(source).count(),
        )
    }

    /** The write check needs its own guard: prove it sees a body without the call as broken. */
    @Test
    fun `the write check refuses a body without the call`() {
        val withoutWrite = "private fun applyPreferredSubtitleTrack() {\n" +
            "    val c = controller ?: return\n" +
            "    val state = _ui.value\n" +
            "    if (state.subtitleTracks.isEmpty()) return\n" +
            "}"
        assertTrue(
            "a body that never calls setPreferredTextLanguage must fail the check " +
                "the real body passes",
            !withoutWrite.contains("setPreferredTextLanguage("),
        )
        assertTrue(
            "and the real body must pass that same check",
            applyPreferredSubtitleTrackBody().contains("setPreferredTextLanguage("),
        )
    }

    /**
     * The `applyPreferredSubtitleTrack` body, sliced between its own markers — a whole-file
     * `contains` would be satisfied by a write anywhere else in the file, and a write in
     * the wrong function is the regression this test exists to catch.
     */
    private fun applyPreferredSubtitleTrackBody(): String {
        val source = File(VM_PATH).readText()
        val start = source.indexOf("private fun applyPreferredSubtitleTrack()")
        assertTrue("applyPreferredSubtitleTrack must exist in $VM_PATH", start >= 0)
        val end = source.indexOf("private fun applyBundleCustomSubtitle()", startIndex = start)
        assertTrue("applyBundleCustomSubtitle must follow applyPreferredSubtitleTrack", end > start)
        return source.substring(start, end)
    }

    private companion object {
        const val VM_PATH = "src/main/kotlin/com/raddstream/app/viewmodel/PlayerViewModel.kt"
    }
}
