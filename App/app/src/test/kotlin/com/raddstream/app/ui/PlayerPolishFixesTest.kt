package com.raddstream.app.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Player-polish fixes (sweep 7 Dec 2026: PL-3, PL-4, PL-5, PL-6, PL-8,
 * PL-10, PL-19, PL-20, removal candidate 14). Each fix below is one or
 * two lines of wiring that a later refactor can silently drop without
 * breaking a compile — a dismiss callback left unwired, a toast removed,
 * a gate moved back to the wrong branch — so this is a drift test over
 * the source itself, in the `PlayerControlSemanticsTest` /
 * `PlayerBackExitTest` pattern: the wiring must stay in the file.
 */
class PlayerPolishFixesTest {

    private val repoRoot: File by lazy {
        var dir: File? = File("").absoluteFile
        while (dir != null) {
            if (File(dir, "brand.properties").isFile) {
                return@lazy dir
            }
            dir = dir.parentFile
        }
        error("brand.properties not found above ${File("").absolutePath}")
    }

    private fun read(relativePath: String): String {
        val file = File(repoRoot, relativePath)
        assertTrue("source file $relativePath is missing at ${file.path}", file.isFile)
        return file.readText()
    }

    private val hud: String by lazy {
        read("App/app/src/main/kotlin/com/raddstream/app/ui/screens/PlayerHud.kt")
    }
    private val chrome: String by lazy {
        read("App/app/src/main/kotlin/com/raddstream/app/ui/screens/PlayerChrome.kt")
    }
    private val notices: String by lazy {
        read("App/app/src/main/kotlin/com/raddstream/app/ui/screens/PlayerNotices.kt")
    }
    private val screen: String by lazy {
        read("App/app/src/main/kotlin/com/raddstream/app/ui/screens/PlayerScreen.kt")
    }
    private val gestures: String by lazy {
        read("App/app/src/main/kotlin/com/raddstream/app/ui/screens/PlayerGestures.kt")
    }
    private val sheets: String by lazy {
        read("App/app/src/main/kotlin/com/raddstream/app/ui/screens/PlayerSheets.kt")
    }
    private val viewModel: String by lazy {
        read("App/app/src/main/kotlin/com/raddstream/app/viewmodel/PlayerViewModel.kt")
    }
    private val uiState: String by lazy {
        read("App/app/src/main/kotlin/com/raddstream/app/player/PlayerUiState.kt")
    }
    private val castTracker: String by lazy {
        read("App/app/src/main/kotlin/com/raddstream/app/player/CastTransferManager.kt")
    }

    // PL-3 — the pills dismiss without acting.

    @Test
    fun `both pills take a dismiss callback`() {
        // SkipSegmentButton and NextEpisodePill each take onDismiss with a
        // default, so the MockupTest call sites without it still compile.
        assertEquals(
            "both pills must take an onDismiss callback",
            2,
            Regex("onDismiss: \\(\\) -> Unit = \\{\\}").findAll(hud).count(),
        )
    }

    @Test
    fun `the screen wires both pill dismissals to the viewmodel`() {
        assertTrue(
            "the skip pill's X must call vm.dismissSkipSegment()",
            screen.contains("onDismiss = { vm.dismissSkipSegment() }"),
        )
        assertTrue(
            "the next-episode pill's X must call vm.dismissNextEpisodePill()",
            screen.contains("onDismiss = { vm.dismissNextEpisodePill() }"),
        )
        assertTrue(
            "a dismissed next-episode pill must stay down for this window",
            screen.contains("!state.nextEpisodePillDismissed"),
        )
    }

    @Test
    fun `the viewmodel keeps the pill dismissals in state`() {
        assertTrue(uiState.contains("val dismissedSkipSegment: MediaSegment? = null"))
        assertTrue(uiState.contains("val nextEpisodePillDismissed: Boolean = false"))
        assertTrue(viewModel.contains("fun dismissSkipSegment()"))
        assertTrue(viewModel.contains("fun dismissNextEpisodePill()"))
    }

    // PL-4 — every pick says so; the zoom chip stays while zoomed.

    @Test
    fun `quality speed and track picks announce themselves`() {
        assertTrue("quality pick must toast its rung", viewModel.contains("Quality: \$label"))
        assertTrue("speed pick must toast its speed", viewModel.contains("Speed: \${label}×"))
        assertTrue("track picks must take an announce flag", viewModel.contains("announce: Boolean = false"))
        assertTrue("the audio sheet must announce its pick", sheets.contains("selectAudioTrack(track, announce = true)"))
        assertTrue("the subtitle sheet must announce its pick", sheets.contains("selectSubtitleTrack(track, announce = true)"))
        assertTrue("turning subtitles off must announce too", sheets.contains("selectSubtitleTrack(null, announce = true)"))
    }

    @Test
    fun `the pinch path announces the zoom and the chip stays while zoomed`() {
        assertTrue("pinch must go through the announcing path", gestures.contains("vm.setAspectFromPinch(AspectMode.ZOOM)"))
        assertTrue("pinch back to fit must announce too", gestures.contains("vm.setAspectFromPinch(AspectMode.FIT)"))
        assertTrue(viewModel.contains("fun setAspectFromPinch(mode: AspectMode)"))
        assertTrue(
            "the zoom chip must stay visible while zoomed, not ride the chrome",
            screen.contains("visible = state.aspect != AspectMode.FIT"),
        )
        assertFalse(
            "the zoom chip must not hide with the chrome after 3 s",
            screen.contains("chromeVisible && state.aspect != AspectMode.FIT"),
        )
    }

    // PL-5 — the spinner waits 300 ms; the start card is capped.

    @Test
    fun `the buffering spinner has its anti-flicker delay`() {
        assertTrue("the screen must gate buffering feedback on a delayed flag", screen.contains("bufferingFeedbackVisible"))
        assertTrue("the delay must be 300 ms", screen.contains("delay(300)"))
        assertTrue("the start card must cap its height", notices.contains("heightIn(max = cardMaxHeight)"))
    }

    // PL-6 — the give-up card's exits are reachable.

    @Test
    fun `the give-up card dismisses on back and outside tap`() {
        assertTrue(notices.contains("dismissOnBackPress = true"))
        assertTrue(notices.contains("dismissOnClickOutside = true"))
        assertTrue("Keep waiting must be a fixed footer with its own reserve", notices.contains("GiveUpKeepWaitingFooterHeight"))
        assertTrue("the actions floor drops now the footer carries Keep waiting", notices.contains("private val GiveUpActionsMinHeight = 72.dp"))
    }

    // PL-8 — doing nothing does nothing.

    @Test
    fun `neither the countdown nor the resume chip auto-fires`() {
        assertFalse(
            "the resume chip must not auto-resolve after 3 s",
            screen.contains("LaunchedEffect(state.resumeOfferMs)"),
        )
        assertFalse(
            "the countdown must not advance the episode at zero",
            viewModel.contains("advanceCrossEpisode"),
        )
        assertTrue(
            "at zero the countdown must yield to the end buttons",
            viewModel.contains("endedHasNextEpisode = true"),
        )
    }

    // PL-10 — a quality switch does not re-arm the start clock.

    @Test
    fun `a quality switch keeps the start clock where it was`() {
        assertTrue(
            "the quality switch must flag itself as a switch, not a start",
            viewModel.contains("isQualitySwitch = true"),
        )
        assertTrue(
            "loadNow must skip the clock arming on a quality switch",
            viewModel.contains("if (!isQualitySwitch)"),
        )
    }

    // PL-19 — the right edge is volume again; volume is a slider, not mute-only.

    @Test
    fun `the edge dead zone gates scrub, not the volume swipe`() {
        val verticalBranch = gestures.substringAfter("DominantAxis.VERTICAL ->")
            .substringBefore("DominantAxis.HORIZONTAL ->")
        assertFalse(
            "a vertical drag from the right edge must reach the volume gesture",
            verticalBranch.contains("inEdgeDeadZone"),
        )
        assertTrue(
            "the dead zone must still exist — it gates the horizontal branch",
            gestures.contains("isInEdgeDeadZone("),
        )
    }

    @Test
    fun `the volume button opens a slider with a mute row`() {
        assertTrue(
            "tap on volume must open the slider popup",
            chrome.contains("{ showVolumeSlider = true }"),
        )
        assertTrue("the popup must carry the mute toggle", chrome.contains("R.string.player_mute"))
        assertTrue("the popup must close itself 2.5 s after the last change", chrome.contains("delay(2500)"))
        assertTrue("the edge feedback must show the level as a number", hud.contains("spec.fraction * 100"))
    }

    // PL-20 — cast gates on initialising, not on a discovered receiver; fullscreen off stays off.

    @Test
    fun `cast gates on the framework initialising and fullscreen off stays off`() {
        assertTrue("the tracker must publish Cast initialising", castTracker.contains("val initialised: StateFlow<Boolean>"))
        assertTrue("the viewmodel must gate the button on initialising", viewModel.contains("castInitialised && allowed"))
        assertTrue(
            "fullscreen off must use the default bar behaviour, not transient",
            screen.contains("BEHAVIOR_DEFAULT"),
        )
    }

    // Removal candidate 14 — the keep status line is gone from the player.

    @Test
    fun `the keep status line is gone from the player chrome`() {
        assertFalse(chrome.contains("KeepTimeRowStatus"))
        assertFalse(chrome.contains("KeepBlockedLine"))
        assertFalse(chrome.contains("keepStatusVisible"))
        assertFalse(chrome.contains("keepBlockedVisible"))
        assertFalse(chrome.contains("onKeepCurrent"))
        assertTrue(
            "the keep action must still exist in the player, in More",
            sheets.contains("R.string.player_keep_offline"),
        )
    }
}
