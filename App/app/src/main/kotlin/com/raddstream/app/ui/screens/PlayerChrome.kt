package com.raddstream.app.ui.screens

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.asPaddingValues
import androidx.compose.foundation.layout.displayCutout
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.requiredWidth
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Slider
import androidx.compose.material3.TextButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import kotlinx.coroutines.delay
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.painter.Painter
import androidx.compose.ui.layout.boundsInWindow
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Popup
import androidx.mediarouter.app.MediaRouteButton
import com.google.android.gms.cast.framework.CastButtonFactory
import com.raddstream.app.R
import com.raddstream.app.brand.Brand
import com.raddstream.app.player.AspectMode
import com.raddstream.app.player.AudioTrackMatcher
import com.raddstream.app.player.GestureSettings
import com.raddstream.app.player.PlayerStatusWord
import com.raddstream.app.player.PlayerUiState
import com.raddstream.app.player.liveMarkPaused
import com.raddstream.app.player.playerStatusWord
import com.raddstream.app.player.SleepMode
import com.raddstream.app.player.StartDeadlineStage
import com.raddstream.app.player.StartPhase
import com.raddstream.app.ui.components.raddFilterChipColors
import com.raddstream.app.ui.components.RaddChip
import com.raddstream.app.ui.components.ScrollingChipRow
import com.raddstream.app.ui.components.rememberReduceMotion
import com.raddstream.app.ui.theme.PlayerChromeTheme
import com.raddstream.app.ui.theme.PlayerOnVideo
import com.raddstream.app.ui.theme.PressHaptics
import com.raddstream.app.ui.theme.RaddCurrent500
import com.raddstream.app.ui.theme.RaddMotion
import com.raddstream.app.ui.theme.brandSp
import com.raddstream.app.ui.theme.paint
import com.raddstream.app.ui.theme.pressScale
import com.raddstream.app.viewmodel.PlayerViewModel
import com.raddstream.app.viewmodel.formatTime
import kotlin.math.roundToInt


// ── 5. Chrome bars ─────────────────────────────────────────────────────────────

/**
 * Review fix (16 Nov): one shared left/right rail for the whole chrome — top
 * bar, live mark, control row, scrubber and time rows all sit on it. 16dp,
 * or the display cutout + 16dp when the cutout is wider. The old chrome used
 * three different rails (4dp / 4dp / 12dp), so the edges never lined up.
 * Spacious pass: the 48dp floor is gone — 48dp rails crowded the title and
 * the seven-control row on a narrow phone for no reason; the cutout rule
 * above still protects notched frames.
 */
internal fun playerSafeRailDp(cutoutLeft: Dp, cutoutRight: Dp): Dp =
    maxOf(16.dp, cutoutLeft + 16.dp, cutoutRight + 16.dp)

/**
 * Video-audit #20 (27 Nov 2026): the bottom control row is seven fixed
 * 48dp controls in two clusters — 376dp — but the 48dp rails leave only
 * 264dp on a 360dp phone, so Fullscreen and More were off-screen in
 * portrait (the code mechanism behind issue 18's missing fullscreen
 * button). The row goes compact when the full row plus rails does not
 * fit: 8dp rails and no gaps between the controls — 336dp of row, which
 * fits a 360dp screen with room to spare. The seven controls never move
 * and none is dropped, and every press target stays 48dp: the repo pins
 * the 48dp minimum target (PlayerControlSemanticsTest), so the row fits
 * by tightening the chrome around the controls, never by shrinking a
 * target. Landscape keeps the full 48dp row. Pure so a JVM test can pin
 * the 360dp arithmetic without a device.
 */
internal val PlayerRowFullWidth = 376.dp
internal val PlayerRowCompactWidth = 336.dp
internal val PlayerRowCompactRail = 8.dp
internal val PlayerRowCompactGap = 0.dp

internal fun playerControlsNeedCompact(screenWidthDp: Int, railDp: Dp): Boolean =
    screenWidthDp.dp < PlayerRowFullWidth + railDp * 2

@Composable
private fun playerChromeRail(): Dp {
    val cutout = WindowInsets.displayCutout.asPaddingValues()
    val direction = LocalLayoutDirection.current
    return playerSafeRailDp(
        cutoutLeft = cutout.calculateLeftPadding(direction),
        cutoutRight = cutout.calculateRightPadding(direction),
    )
}

@Composable
internal fun TopBar(state: PlayerUiState, onBack: () -> Unit, onLock: () -> Unit, onShowSleepSheet: () -> Unit = {}) {
    val print = state.activeRendition
    val rail = playerChromeRail()
    // P2-6 (road to 100/100, audit B-24): a standard gradient scrim — the
    // luminance-staged scaling is gone. The top stops (0.82 → 0.35 →
    // transparent) are the long-standing scrims, now fixed: bright art no
    // longer strengthens them and dark art no longer lightens them, so the
    // bar reads the same over every frame. The poster-luminance helpers
    // (scrimScaleFor / rememberPosterLuminance) are deleted with it.
    val topGradient = Brush.verticalGradient(
        colors = listOf(
            Color.Black.copy(alpha = 0.82f),
            Color.Black.copy(alpha = 0.35f),
            Color.Transparent,
        )
    )
    // P4 (player fixes): the bar follows the title — 56dp for a one-line
    // title, 72dp for a two-line one. The height is a floor; content taller
    // than the floor grows the box on its own, so a wrapping title is never
    // clipped by the bar, at 1.3x font or any other size.
    var titleLines by remember { mutableStateOf(1) }
    Box(
        modifier = Modifier
            .fillMaxWidth()
            // Hate-audit H21 (Robo P8): when the system bars are transiently
            // revealed (edge swipe) the title must clear the status bar —
            // statusBarsPadding is a no-op while the bars are hidden, so
            // the immersive frame is untouched.
            .statusBarsPadding()
            .background(topGradient)
            // Cinema (Nov 2026): 56dp — the 48dp icon row + 6dp of padding.
            // The press targets stay 48dp; only the bar gets shorter.
            .heightIn(min = if (titleLines > 1) CinemaChrome.TOP_BAR_TWO_LINE_DP.dp else CinemaChrome.TOP_BAR_MIN_DP.dp)
            .padding(start = rail, end = rail, top = 2.dp, bottom = 4.dp),
    ) {
    Row(
        modifier = Modifier
            .fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        IconButton(onClick = onBack) {
            Icon(
                painter = painterResource(R.drawable.ic_player_back),
                contentDescription = stringResource(R.string.player_back),
                tint = PlayerOnVideo.text,
                // Cinema (Nov 2026): the glyph shrinks to 20dp; the IconButton
                // press target stays 48dp.
                modifier = Modifier.size(20.dp),
            )
        }
        Spacer(Modifier.width(6.dp))
        Column(Modifier.weight(1f)) {
            // Round 3 (P4 award lift): the title crossfades + slides 200ms
            // when it changes (next episode, print switch) — the bar never
            // cuts from one title to the next. Under reduced motion the
            // swap is a 30ms crossfade with no slide, same as the chrome
            // fade. Only the title animates; the subtitle is static text
            // under it, so the bar height never jumps mid-fade.
            // Screenshot pass 2 (30 Nov 2026): the old fallback was
            // `print?.displayLabel()` — but displayLabel() is quality
            // language only ("1080p · High bitrate", or "Standard quality"
            // when nothing is known; Session 121: a title is not a quality),
            // so a live channel whose pending title was missing showed
            // "Standard quality" in the title slot. A missing title reads as
            // the app name, never as a quality rung.
            val titleText = state.pendingTitle?.takeIf { it.isNotBlank() } ?: Brand.name
            val reduceMotion = rememberReduceMotion()
            AnimatedContent(
                targetState = titleText,
                transitionSpec = {
                    if (reduceMotion) {
                        fadeIn(tween(REDUCED_MOTION_FADE_MS)) togetherWith
                            fadeOut(tween(REDUCED_MOTION_FADE_MS))
                    } else {
                        (fadeIn(tween(200, easing = RaddMotion.EmphasizedDecelerate)) +
                            slideInVertically(tween(200, easing = RaddMotion.EmphasizedDecelerate)) { it / 4 }) togetherWith
                            (fadeOut(tween(200, easing = RaddMotion.EmphasizedAccelerate)) +
                                slideOutVertically(tween(200, easing = RaddMotion.EmphasizedAccelerate)) { -it / 4 })
                    }
                },
                label = "player-title",
            ) { title ->
                Text(
                    title,
                    color = PlayerOnVideo.text,
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                    // P4 (player fixes): the full title, up to two lines — static
                    // text, never a marquee. A marquee is a motion affordance, and
                    // under reduced motion it must never run; two-line static text
                    // is the same title on every device. Ellipsis only if it still
                    // overflows at two lines.
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                    onTextLayout = { titleLines = it.lineCount },
                )
            }
            if (print != null) {
                // Spacious pass: the subtitle is the year, on one line —
                // nothing else. The "Auto" tag is gone: the rung already
                // owns it in the HUD and in the More sheet's Quality row,
                // so the bar never repeats it. Quality is owned by the
                // persistent HUD + the More sheet's Quality row
                // (single-owner rule). A quality that moves on its own is
                // still never mistaken for a hand-picked one: the HUD and
                // the row say Auto.
                // Review fix (16 Nov): a live channel has no subtitle at all — the
                // single live mark rides the bottom row, and a live picture has
                // no year or rung to print. The title centres vertically on its own.
                // Hate-audit H17: the "• HLS" half was engineer jargon; a viewer
                // does not need the transport, on live or on VOD.
                val subtitle = if (state.isLive) {
                    ""
                } else {
                    state.titleYear?.toString() ?: ""
                }
                if (subtitle.isNotBlank()) {
                    Text(
                        subtitle,
                        // E-C2: 11sp white at 72% over the 53%-black top bar was
                        // ~3.13:1 over a bright frame. Full white now.
                        color = PlayerOnVideo.text,
                        style = MaterialTheme.typography.labelSmall,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
        }
        // P2-6 (road to 100/100, audit B-24): the sleep icon shows only
        // while a sleep timer is actually running — COUNTDOWN (with the
        // remaining time) or END_OF_VIDEO (sleep at the end of this video,
        // which is a running timer too and previously showed nothing).
        // OFF shows no icon: an inactive feature is never advertised.
        // Spacious pass: the icon is a full 48dp tap target (the 16dp
        // glyph is display-only no longer) that opens the Sleep sheet.
        if (state.sleep.mode != SleepMode.OFF) {
            val sleepDescription = if (state.sleep.mode == SleepMode.COUNTDOWN) {
                stringResource(R.string.player_sleep_remaining, state.sleep.remainingMs.formatTime())
            } else {
                stringResource(R.string.player_sleep_timer)
            }
            IconButton(onClick = onShowSleepSheet, modifier = Modifier.size(48.dp)) {
                Icon(
                    painter = painterResource(R.drawable.ic_player_bedtime),
                    contentDescription = sleepDescription,
                    tint = RaddCurrent500,
                    modifier = Modifier.size(16.dp),
                )
            }
        }
        // P1 (player fixes): the speed pill is GONE from this bar — the
        // More sheet's Speed row is the single owner and the single control
        // for speed now. A second pill here would be a second owner.
        // Session 121 (P-35): the keep chip lived here and squeezed the title to a
        // stub ("Ali Baba …") on a narrow phone. It now rides its own row above
        // the scrubber in BottomControls, where it cannot crowd anything.
        IconButton(onClick = onLock) {
            Icon(
                painter = painterResource(R.drawable.ic_player_lock),
                contentDescription = stringResource(R.string.player_lock),
                tint = PlayerOnVideo.text,
                // Cinema (Nov 2026): the glyph shrinks to 20dp; the IconButton
                // press target stays 48dp.
                modifier = Modifier.size(20.dp),
            )
        }
        // MX #6 (chrome diet): the print-switch button is gone from this bar —
        // it opened the print sheet, and the More sheet already has the
        // identical "Prints" row, so a source switch is one extra tap via
        // More instead of a permanent 48dp slot crowding the title.
        // P0-10 (road to 100/100, audit B-16): the decoder switch is gone
        // from this bar - plain jade "HW"/"SW" text was engineer-facing
        // diagnostic chrome in a prime slot. The switch lives in More ->
        // "Playback issue?" -> Decoder (PlayerSheets.kt, error-gated - shown
        // only after a playback error); the auto-fallback HW->SW with its
        // settled banner already lives in PlaybackService, so nothing is
        // lost.
        // P0-10 (audit B-23): Cast is back in the top bar, far right -
        // removing it was a regression. The same standard route-picker
        // Detail uses, composed when Cast can initialise on this device
        // (state.castAvailable folds the server flag, the lock state and
        // Cast initialising — PL-20: gating on a discovered receiver hid
        // the button on every receiver-less network, and the picker itself
        // reports "no devices" when there is nothing to cast to), so the
        // bar stays clean for everyone else. Bare 48dp like back and lock -
        // the bar's own gradient scrim is the contrast plate, no extra
        // circle.
        if (state.castAvailable) {
            PlayerCastButton()
        }
        }
    }
}

/**
 * P0-10 (road to 100/100, audit B-23): the player top bar's Cast button.
 * A `MediaRouteButton` is a View, not a composable, and the framework owns
 * the picker dialog plus the button's own connected / connecting states
 * ([CastButtonFactory.setUpMediaRouteButton]) - the same standard
 * route-picker Detail's cast button uses. No prose of its own: the
 * description comes from `detail_cast`, the same word Detail announces.
 */
@Composable
private fun PlayerCastButton() {
    val description = stringResource(R.string.detail_cast)
    AndroidView(
        factory = { context ->
            MediaRouteButton(context).apply {
                CastButtonFactory.setUpMediaRouteButton(context, this)
                contentDescription = description
            }
        },
        modifier = Modifier.size(48.dp),
    )
}

/**
 * The centre transport (mockup): a large frosted play/pause button on the
 * picture, flanked by visible ±10s skip buttons — every rival shows them,
 * and the hidden double-tap alone was both undiscoverable and accident-prone
 * (hate-audit H5/H13). The skips are VOD-only: a live channel has no
 * position to move, so on live the centre button stands alone.
 *
 * PL-1 (7 Dec 2026, device): the centre transport is paused-only again.
 * Showing the 72dp play/pause + ±10s skips dead-centre for 3 s on every
 * mid-play chrome reveal covered the picture the viewer was watching, and
 * the bottom row already carries play/pause while playing. The P2-3
 * reversal (show while playing) is itself reversed: the centre button's
 * job is the big pause target when playback is stopped. An ended title
 * still restarts from the beginning (isPlaying is false then, so the play
 * glyph shows and onPlayFromStart runs, exactly as before).
 *
 * Never over a start card (the card narrates the wait) and never over the
 * buffering spinner (the two would stack). A tap here toggles play/pause
 * only: the button sits in the chrome layer above the gesture plane, so the
 * tap is consumed here and never also toggles the chrome. When the chrome
 * auto-hides, the button goes with it and the picture is clean. An ended
 * title restarts from the beginning, the same rule the bottom bar's play
 * button follows. The centre button and double-tap-centre share one toggle
 * path ([com.raddstream.app.viewmodel.PlayerViewModel.togglePlayPause]); a
 * double-tap on the button is one toggle, not two — the second tap inside
 * the platform double-tap window is the double-tap's second half, not a
 * new press, so it is dropped.
 */

/**
 * Frame-audit P4 (29 Nov 2026): the one play/pause icon rule, shared by
 * both real controls ([CenterPlayPause] and the bottom-row primary) so
 * they can never disagree: ▶ while paused, ⏸ while playing. The audit's
 * "corner pause button showing the wrong state" was the subtitles
 * button's jade disc misread in a still frame — the two real controls
 * already toggled correctly — but the choice lived in two separate
 * ternaries, so this helper pins it in one place, with a test.
 */
internal fun playPauseIconRes(isPlaying: Boolean): Int =
    if (isPlaying) R.drawable.ic_player_pause else R.drawable.ic_player_play_filled
@Composable
internal fun CenterPlayPause(
    state: PlayerUiState,
    onTogglePlayPause: () -> Unit,
    onPlayFromStart: () -> Unit,
    onSeekBy: (Long) -> Unit,
) {
    if (state.startPhase != StartPhase.NONE || state.isBuffering) return
    // PL-1: paused-only — while playing the bottom row is the transport
    // and the picture stays clean.
    if (state.isPlaying) return
    val label = if (state.isPlaying) {
        stringResource(R.string.player_pause_centre)
    } else {
        stringResource(R.string.player_play_centre)
    }
    var lastCentreToggleNs by remember { mutableLongStateOf(0L) }
    // Round 3: press spring + haptic tick on the centre transport
    // (PressFeedback) — the paused-state play button is a primary control,
    // and until now it pressed with no scale and no tick.
    val playSource = remember { MutableInteractionSource() }
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            if (!state.isLive) {
                CentreSkipButton(
                    icon = painterResource(R.drawable.ic_player_replay_10),
                    label = stringResource(R.string.player_rewind_10),
                    onClick = { onSeekBy(-10_000L) },
                )
            }
            Surface(
                color = PlayerOnVideo.chipFill,
                shape = CircleShape,
                modifier = Modifier
                    // Cinema (Nov 2026): 88 → 72dp — the frosted circle is an
                    // affordance, not a poster. Spacious pass: 72 → 64dp —
                    // the 64dp press target still clears the 48dp floor.
                    .size(64.dp)
                    .pressScale(playSource)
                    .clickable(
                        onClick = {
                            val now = System.nanoTime()
                            if (now - lastCentreToggleNs > 300_000_000L) {
                                lastCentreToggleNs = now
                                if (state.isEnded) onPlayFromStart() else onTogglePlayPause()
                            }
                        },
                        role = Role.Button,
                        interactionSource = playSource,
                    )
                    .semantics { contentDescription = label },
            ) {
                PressHaptics(playSource)
                Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    Icon(
                        painter = painterResource(playPauseIconRes(state.isPlaying)),
                        contentDescription = null,
                        tint = PlayerOnVideo.text,
                        modifier = Modifier.size(32.dp),
                    )
                }
            }
            if (!state.isLive) {
                CentreSkipButton(
                    icon = painterResource(R.drawable.ic_player_forward_10),
                    label = stringResource(R.string.player_forward_10),
                    onClick = { onSeekBy(10_000L) },
                )
            }
        }
    }
}

/** One ±10s flank of the centre transport: a 48dp frosted circle, same chrome. */
@Composable
private fun CentreSkipButton(
    icon: Painter,
    label: String,
    onClick: () -> Unit,
) {
    // Round 3: the flanks get the same press spring + haptic tick as the
    // centre button (PressFeedback) — a ±10s skip is a primary control.
    val interactionSource = remember { MutableInteractionSource() }
    Surface(
        color = PlayerOnVideo.chipFill,
        shape = CircleShape,
        modifier = Modifier
            .size(48.dp)
            .pressScale(interactionSource)
            .clickable(onClick = onClick, role = Role.Button, interactionSource = interactionSource)
            .semantics { contentDescription = label },
    ) {
        PressHaptics(interactionSource)
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Icon(painter = icon, contentDescription = null, tint = PlayerOnVideo.text, modifier = Modifier.size(24.dp))
        }
    }
}

/**
 * The centre of the picture holds exactly one thing while the picture is not
 * there yet: the buffering spinner. Once playback is under way the centre
 * belongs to [CenterPlayPause] — the frosted play/pause button — and this
 * spinner stands down, so the two never overlap. (Ghost mode already proved
 * the spinner-only shape; the mockup redesign puts transport on the picture
 * too, where the thumb already is.)
 */
@Composable
internal fun CenterSpinner(state: PlayerUiState) {
    if (state.startPhase == StartPhase.NONE && !state.isBuffering) return
    // Player card fix (Nov 2026): while the start-notice card is up
    // (HINT/ACTIONS) its own spinner is the one — a second centre
    // spinner reads as something broken. During SILENT the card is
    // hidden, so this spinner is the only one; after start it is the
    // buffering spinner.
    if (state.startPhase != StartPhase.NONE &&
        state.startDeadlineStage != StartDeadlineStage.SILENT
    ) return
    val chrome = PlayerChromeTheme.Default
    // F-04: resolved here, at composition time — stringResource() is a
    // @Composable call and cannot run inside the semantics {} lambda below
    // (compile error: "@Composable invocations can only happen from the
    // context of a @Composable function").
    val bufferingLabel = stringResource(R.string.player_buffering)
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
        Surface(
            color = chrome.chip,
            shape = CircleShape,
            // F-04: the spinner is paint only — without a live region
            // TalkBack never says the player is buffering. Polite, with
            // the buffering sentence as the spoken text.
            modifier = Modifier.semantics(mergeDescendants = true) {
                liveRegion = LiveRegionMode.Polite
                contentDescription = bufferingLabel
            },
        ) {
            // F4 (Batch B): the centre spinner was 44dp in a 72dp chip —
            // the round-2 re-review read it as very small against the
            // playback area, with no visible buffering progress. The ring
            // is 56dp in an 88dp chip now, and the buffering notice below
            // carries the buffered percent.
            Box(Modifier.size(88.dp), contentAlignment = Alignment.Center) {
                CircularProgressIndicator(
                    color = PlayerOnVideo.text,
                    strokeWidth = 4.dp,
                    modifier = Modifier.size(56.dp),
                )
            }
        }
    }
}

/**
 * The whole chrome of Ghost mode ([com.raddstream.app.player.ViewMode.PURE_CINEMA]) — and
 * the only thing left when the frame is deliberately furniture-free:
 *
 *  - no scrim across the picture and no scrim behind a pause: the frame keeps its own
 *    brightness whether you are playing or paused, which is the entire point of the mode;
 *  - no giant centre play button. Transport lives at the bottom-left edge;
 *  - three small chips hugging the edges (back + title, transport + time, exit + lock), each
 *    with its own rounded backing so it stays readable over a white frame without any of
 *    them dimming the image;
 *  - a 2dp played-progress line along the very top edge, so position is legible without a
 *    bar sitting on top of the picture.
 *
 * It fades on the same timer as the normal bars, a single tap brings it back, and a
 * two-finger tap rewinds [com.raddstream.app.player.GestureSettings.cinemaRewindMs] — the
 * affordance that makes a chrome-less frame still usable. The exit chip is why leaving is
 * never a hunt: one tap returns the full MX chrome.
 */
@Composable
internal fun EdgeHud(
    state: PlayerUiState,
    onBack: () -> Unit,
    onPlayFromStart: () -> Unit,
    onTogglePlayPause: () -> Unit,
    onToggleViewMode: () -> Unit,
    onLock: () -> Unit,
) {
    val played = if (state.durationMs > 0) {
        (state.positionMs.toFloat() / state.durationMs).coerceIn(0f, 1f)
    } else {
        0f
    }
    val chrome = PlayerChromeTheme.Default
    Box(Modifier.fillMaxSize()) {
        // Progress, painted on the edge of the frame rather than across the image.
        // F29 (Batch B): no line on a live stream — position over a DVR-window
        // duration is not progress, and the bar would imply a scrub that does
        // not exist.
        if (!state.isLive) {
            Box(
                Modifier
                    .fillMaxWidth()
                    .align(Alignment.TopStart)
                    .height(2.dp)
                    .background(chrome.track),
            ) {
                Box(
                    Modifier
                        .fillMaxWidth(played)
                        .height(2.dp)
                        .background(chrome.played),
                )
            }
        }

        // Top-left: leave, and what is playing.
        Row(
            modifier = Modifier
                .align(Alignment.TopStart)
                .padding(start = 6.dp, top = 6.dp)
                .background(chrome.chip, CircleShape)
                .padding(horizontal = 6.dp, vertical = 2.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            ControlTarget(label = stringResource(R.string.player_back), onClick = onBack) {
                Icon(
                    painter = painterResource(R.drawable.ic_player_back),
                    contentDescription = null,
                    tint = PlayerOnVideo.text,
                    modifier = Modifier.size(20.dp),
                )
            }
            Text(
                // Screenshot pass 2 (30 Nov 2026): displayLabel() is quality
                // language ("Standard quality"), never a title — same rule as
                // the top bar. A missing title reads as the app name.
                text = state.pendingTitle?.takeIf { it.isNotBlank() } ?: Brand.name,
                color = PlayerOnVideo.mutedText,
                fontSize = brandSp(12),
                fontWeight = FontWeight.Medium,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier
                    .widthIn(max = 220.dp)
                    .padding(end = 8.dp),
            )
        }

        // Bottom-left: transport. Tapping it at the end of a file replays from the top,
        // because this mode has no separate "play again" furniture to fall back on.
        Row(
            modifier = Modifier
                .align(Alignment.BottomStart)
                .padding(start = 6.dp, bottom = 10.dp)
                .background(chrome.chip, CircleShape)
                .padding(horizontal = 6.dp, vertical = 2.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            ControlTarget(
                // CL-5: the Ghost-mode edge control is the centre control by
                // another name — it says "Pause video"/"Play video", not bare
                // "Pause"/"Play". Robo run 4 flagged two "Play" controls; the
                // centre button now says "Play video", and this one is the
                // centre button in Ghost mode, so it says the same.
                label = if (state.isPlaying) stringResource(R.string.player_pause_centre) else stringResource(R.string.player_play_centre),
                onClick = { if (state.isEnded) onPlayFromStart() else onTogglePlayPause() },
            ) {
                Icon(
                    painter = if (state.isPlaying && !state.isBuffering) painterResource(R.drawable.ic_player_pause) else painterResource(R.drawable.ic_player_play_filled),
                    contentDescription = null,
                    tint = PlayerOnVideo.text,
                    modifier = Modifier.size(20.dp),
                )
            }
            Text(
                // Session 121 (P-11): same rule as the bottom bar — "Loading…" while
                // the start is in flight, position alone once playing with an
                // unknown total, never a "--:--" total that was never measured.
                text = if (state.startPhase != StartPhase.NONE) {
                    stringResource(R.string.app_loading)
                } else if (!state.isLive && state.durationMs > 0) {
                    stringResource(
                        R.string.player_time_of,
                        state.positionMs.formatTime(),
                        state.durationMs.formatTime(),
                    )
                } else {
                    state.positionMs.formatTime()
                },
                color = PlayerOnVideo.mutedText,
                // P2-6 (audit B-24): 12sp — the Ghost-mode time is a player
                // time too, so it reads at the same 12sp floor as the
                // scrubber row's times.
                fontSize = brandSp(12),
                modifier = Modifier.padding(end = 8.dp),
            )
        }

        // Bottom-right: the way back to the full chrome, plus the lock.
        Row(
            modifier = Modifier
                .align(Alignment.BottomEnd)
                .padding(end = 6.dp, bottom = 10.dp)
                .background(chrome.chip, CircleShape)
                .padding(horizontal = 4.dp, vertical = 2.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            ControlTarget(label = stringResource(R.string.player_leave_cinema), onClick = onToggleViewMode) {
                Icon(
                    painter = painterResource(R.drawable.ic_player_local_movies),
                    contentDescription = null,
                    tint = RaddCurrent500,
                    modifier = Modifier.size(20.dp),
                )
            }
            ControlTarget(label = stringResource(R.string.player_lock), onClick = onLock) {
                Icon(
                    painter = painterResource(R.drawable.ic_player_lock),
                    contentDescription = null,
                    tint = PlayerOnVideo.text,
                    modifier = Modifier.size(18.dp),
                )
            }
        }
    }
}

@Composable
internal fun BottomControls(
    state: PlayerUiState,
    onPlayFromStart: () -> Unit,
    onTogglePlayPause: () -> Unit,
    onToggleMute: () -> Unit,
    onShowSubtitleSheet: () -> Unit,
    onToggleFullscreen: () -> Unit,
    onShowMoreSheet: () -> Unit,
    onSeekTo: (Long) -> Unit,
    // P1-15 (audit B-17): the row is fixed now, so the ±10 s skips arrive
    // as a relative seek — the same vm.seekBy the More sheet's rows use —
    // never a ViewModel call, so the row stays a pure view of the state.
    onSeekBy: (Long) -> Unit,
    onSetUserVolume: (Float) -> Unit,
    onEnterPip: () -> Unit,
    onActivity: () -> Unit,
    onScrubPreview: (Long) -> Unit = {},
    onScrubCommit: (Long) -> Unit,
    // SC §3: tapping an actor on the pause strip searches them, the same
    // route the detail screen's cast chips take.
    onActorClick: (String) -> Unit = {},
) {
    // P1-16 (road to 100/100, audit B-21): the pause X-Ray is one line
    // that expands on tap. A fresh pause always starts collapsed, and
    // resuming collapses it again — the cast is never advertised on
    // every pause, only when the viewer asks for it.
    var xrayExpanded by remember { mutableStateOf(false) }
    LaunchedEffect(state.isPlaying) {
        if (state.isPlaying) xrayExpanded = false
    }
    // P1-15 (audit B-18): tap on volume opens the inline vertical
    // slider, floating just above the volume button — no dialog, so the
    // video stays visible while the level is adjusted. PL-19 (player
    // polish): tap used to mute only, and the slider hid behind a
    // long-press nobody discovers — a mute-only button is not a volume
    // control. Mute lives inside the popup now; a long-press still
    // opens it too.
    var showVolumeSlider by remember { mutableStateOf(false) }
    var volumeAnchor by remember { mutableStateOf<Rect?>(null) }
    val volumePercent = (state.userVolume * 100).toInt()
    val chrome = PlayerChromeTheme.Default
    val rail = playerChromeRail()
    // Video-audit #20 (27 Nov 2026): the seven 48dp controls need 376dp
    // plus rails — on a 360dp phone the full row cannot fit, so the row
    // goes compact (8dp rails, no gaps between the controls) instead of
    // clipping Fullscreen and More off the edge. The press targets stay
    // 48dp — the minimum-target rule is pinned, so only the chrome
    // tightens. The compact decision reads the screen width, so a
    // landscape frame and a wide tablet keep the full 48dp row.
    val compactControls = playerControlsNeedCompact(LocalConfiguration.current.screenWidthDp, rail)
    val controlRail = if (compactControls) PlayerRowCompactRail else rail
    val controlGap = if (compactControls) PlayerRowCompactGap else 8.dp
    // Review fix (16 Nov): the bottom scrim is a full-height gradient — the
    // old one went transparent exactly where the live mark sits, so the mark
    // read over a bright ticker instead of over the dark. P2-6 (audit
    // B-24): the stops are fixed now, not scaled by poster luminance —
    // the standard gradient scrim, the same over every frame.
    val bottomGradient = Brush.verticalGradient(
        colors = listOf(
            Color.Transparent,
            Color.Black.copy(alpha = 0.48f),
            Color.Black.copy(alpha = 0.92f),
        )
    )
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.BottomCenter) {
        Column(
            Modifier
                .fillMaxWidth()
                .background(bottomGradient)
                // Cinema (Nov 2026): 136 → 104dp — scrubber 48 + controls 48 +
                // 8dp of bottom padding. The press targets stay 48dp; only the
                // bar gets shorter.
                // P1 (player fixes): 104 → 96dp. The 8dp comes off the bottom
                // padding alone (8dp → 0dp): the bar sits flush to the
                // immersive frame's bottom edge, and every press target stays
                // 48dp — the bar shrinks by tightening the gap, never by
                // shrinking a target. See [CinemaChrome.BOTTOM_BAR_MIN_DP].
                // Video-audit #20 (27 Nov 2026): the Column carries no
                // horizontal padding any more — the scrubber/time rows take
                // the full rail, and the control row takes its own (narrower)
                // rail when compact, so the seven controls fit a 360dp
                // screen instead of clipping off its edge.
                .heightIn(min = CinemaChrome.BOTTOM_BAR_MIN_DP.dp),
        ) {
            // P1-16 (road to 100/100, audit B-21): pause is discovery,
            // but the X-Ray is ONE line now — the context line (episode ·
            // quality · audio · subtitles, P9 round 2) with a chevron.
            // The cast chips only appear when the viewer taps the line;
            // a pause no longer advertises the whole cast on every
            // pause, and the strip never appears mid-play (it would
            // steal the picture). The cast list itself is the loaded
            // signal — it is empty until the title stages it. The line
            // shows whenever paused (the rung alone is worth naming);
            // the chips only when cast is known AND the line is open.
            if (!state.isPlaying) {
                // The episode label is formatted from the string resource
                // here (series only, both numbers > 0) — the pure line
                // below only joins parts that already exist.
                val episodeLabel = if (state.isSeriesScope) {
                    state.activeRendition?.coverage?.let { cov ->
                        if (cov.season > 0 && cov.ordinal > 0) {
                            stringResource(R.string.player_episode_label, cov.season, cov.ordinal)
                        } else {
                            null
                        }
                    }
                } else {
                    null
                }
                val xrayLine = xrayContextLine(
                    episodeLabel = episodeLabel,
                    quality = state.qualityLabel,
                    // Video-audit #17 (27 Nov 2026): the Audio field names
                    // the real language ("Urdu") when the track has one,
                    // and is hidden entirely when there is only one audio
                    // track — a single track needs no label, and a raw
                    // muxer id ("audio_0") is never printed. See
                    // [AudioTrackMatcher.displayAudioName].
                    audio = state.audioTracks
                        .takeIf { it.size > 1 }
                        ?.firstOrNull { it.selected }
                        ?.let { AudioTrackMatcher.displayAudioName(it.language, it.label) }
                        ?.let { stringResource(R.string.player_audio_label, it) },
                    // Spacious pass: the "Subtitles: Off" segment is
                    // dropped when no track is active — the line names a
                    // subtitle only when one is on. The "Off" word still
                    // exists for the More sheet's Subtitles row, which
                    // names the state of its own control.
                    subtitle = if (subtitleActive(state)) {
                        stringResource(
                            R.string.player_subtitles_label,
                            subtitleStatusLabel(state, stringResource(R.string.player_off_label)),
                        )
                    } else {
                        null
                    },
                )
                if (xrayLine.isNotBlank()) {
                    val hasCast = state.castNames.isNotEmpty()
                    val expandLabel = stringResource(
                        if (xrayExpanded) R.string.player_xray_hide_cast else R.string.player_xray_show_cast,
                    )
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(start = rail, end = rail, top = 4.dp)
                            .then(
                                if (hasCast) {
                                    Modifier
                                        .clickable(
                                            role = Role.Button,
                                            onClick = { xrayExpanded = !xrayExpanded },
                                        )
                                        .semantics { contentDescription = expandLabel }
                                } else {
                                    Modifier
                                },
                            ),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            xrayLine,
                            color = PlayerOnVideo.text.copy(alpha = 0.75f),
                            fontSize = brandSp(12),
                            maxLines = if (xrayExpanded) 2 else 1,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f),
                        )
                        if (hasCast) {
                            Icon(
                                painter = painterResource(
                                    if (xrayExpanded) R.drawable.ic_action_keyboard_arrow_up
                                    else R.drawable.ic_action_keyboard_arrow_down,
                                ),
                                contentDescription = null,
                                tint = PlayerOnVideo.mutedText,
                                modifier = Modifier.size(16.dp),
                            )
                        }
                    }
                    if (xrayExpanded && hasCast) {
                        // A4-F3: rides ScrollingChipRow + RaddChip now — the fade
                        // and the row are the shared component, not a hand-rolled
                        // copy. The cast strip gains the fade the other rows
                        // already had.
                        ScrollingChipRow(
                            modifier = Modifier.padding(top = 8.dp),
                            contentPadding = PaddingValues(start = 0.dp, end = 16.dp),
                        ) {
                            // F-06: keyed by index + name, not by name alone —
                            // staged cast data can list the same actor twice, and
                            // two items sharing a Lazy key throw at composition.
                            // The duplicate chip still renders (same label, same
                            // search target); only the crash is gone.
                            itemsIndexed(state.castNames, key = { index, actor -> "$index:$actor" }) { _, actor ->
                                RaddChip(
                                    selected = false,
                                    onClick = { onActorClick(actor) },
                                    label = { Text(actor, maxLines = 1) },
                                    colors = raddFilterChipColors(),
                                )
                            }
                        }
                    }
                }
            }
            // P1-16 (road to 100/100, audit B-21): the KeepChip row is
            // gone — its own 48dp row above the scrubber made the paused
            // stack three rows tall. Removal candidate 14 (player polish)
            // removed the keep status from this row entirely: it duplicated
            // the Downloads tab, and the keep action lives in More →
            // "Keep for offline".
            // F19b (Batch A): the seek bar and its time row only exist once the
            // player knows a duration. A live stream never reports one
            // (ExoPlayer's duration stays TIME_UNSET, so durationMs stays 0),
            // which used to leave a dead scrubber reading "0:00 / --:--" under a
            // live picture. A VOD's duration is known at prepare, so the bar
            // appears as soon as playback can start; while the start card is up
            // the card itself narrates the phase, so nothing is lost.
            // F29 (Batch B): the duration gate was not enough — a live HLS
            // playlist can report a finite DVR-window duration (Discover
            // Pakistan: 2:00:12), and the scrubber came back with it. The
            // gate is the explicit live flag now: a live stream gets no
            // scrubber and no time row at all, only a LIVE mark in their
            // place, whatever duration the playlist claims.
            if (!state.isLive && state.durationMs > 0) {
                // MX #6 (chrome diet): the time row is merged into the
                // scrubber row — position (+ status word) flanks the track
                // on the left, duration on the right, the YouTube pattern.
                // One full text row leaves the bottom bar; every value
                // stays, including the status word (audit #3/#4: the viewer
                // must tell loading, paused and buffering apart at a
                // glance). The "--:--" fallback stays even though the guard
                // above already proves a duration — a duration the player
                // has not learned yet is not a time to show.
                val statusWord = when (
                    playerStatusWord(state.startPhase, state.isBuffering, state.isPlaying)
                ) {
                    PlayerStatusWord.LOADING -> stringResource(R.string.app_loading)
                    PlayerStatusWord.BUFFERING -> stringResource(R.string.player_buffering)
                    PlayerStatusWord.PAUSED -> stringResource(R.string.player_paused)
                    PlayerStatusWord.NONE -> null
                }
                Row(
                    Modifier
                        .fillMaxWidth()
                        .padding(start = rail, end = rail),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        text = state.positionMs.formatTime(),
                        color = PlayerOnVideo.text,
                        // P2-6 (road to 100/100, audit B-24): the times read
                        // at 12sp, not 11sp — 11sp is below the 12–14sp 2026
                        // floor for player times. The labelSmall weight and
                        // tracking stay; only the size moves.
                        style = MaterialTheme.typography.labelSmall.copy(fontSize = brandSp(12)),
                    )
                    if (statusWord != null) {
                        Spacer(Modifier.width(4.dp))
                        Text(statusWord, color = PlayerOnVideo.mutedText, style = MaterialTheme.typography.labelSmall.copy(fontSize = brandSp(12)))
                    }
                    Scrubber(
                        modifier = Modifier
                            .weight(1f)
                            .padding(horizontal = 4.dp),
                        chrome = chrome,
                        positionMs = state.positionMs,
                        bufferedMs = state.bufferedMs,
                        durationMs = state.durationMs,
                        enabled = state.seekEnabled,
                        onSeek = { onSeekTo(it) },
                        onScrubPreview = onScrubPreview,
                        onScrubCommit = onScrubCommit,
                        onActivity = onActivity,
                        episodes = state.activeRendition?.coverage?.episodes.orEmpty(),
                    )
                    Text(
                        state.durationMs.takeIf { it > 0 }?.formatTime() ?: "--:--",
                        color = PlayerOnVideo.text,
                        // P2-6 (audit B-24): 12sp, the same floor as the
                        // position time — see the position Text above.
                        style = MaterialTheme.typography.labelSmall.copy(fontSize = brandSp(12)),
                    )
                    // P1-16 (road to 100/100, audit B-21): the keep status
                    // used to ride this row — removal candidate 14 (player
                    // polish): it duplicated the Downloads tab's keep state
                    // (same words, same progress, plus title, bytes, speed
                    // and actions there), so the line is gone and the row
                    // is the time row again. The keep action itself lives
                    // in More → "Keep for offline".
                }
            } else if (state.isLive) {
                // Review fix (16 Nov): the single live mark in the whole
                // chrome — jade while playing, muted grey reading PAUSED
                // while paused, so a frozen live picture never reads live.
                // Video-audit #3 (27 Nov 2026): a buffering live picture
                // is not paused — ExoPlayer reports isPlaying false while
                // BUFFERING, so the mark used to flick LIVE ↔ PAUSED every
                // ~2 s on the Madani rebuffer cycle. [liveMarkPaused] keeps
                // the LIVE mark through a stall; only a settled pause reads
                // PAUSED.
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    modifier = Modifier.padding(start = rail, end = rail, bottom = 8.dp),
                ) {
                    LiveMark(paused = liveMarkPaused(state.isPlaying, state.isBuffering, state.startPhase))
                }
            }
            // P1-15 (audit B-17): fixed positions — the row is the same seven
            // controls, in the same order, in every context. A control that
            // moves depending on context cannot be learned, so the flexible
            // slots are gone: Speed, Quality and Next Episode live in More
            // (their single owners), and the row never re-resolves. Two
            // clusters, as before — transport on the left, tools on the
            // right. The volume button stays in the transport cluster: tap
            // opens the inline slider with its mute row (PL-19), long-press
            // opens it too (B-18).
            Row(
                Modifier
                    .fillMaxWidth()
                    .padding(start = controlRail, end = controlRail),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Row(
                    modifier = Modifier.testTag("player-controls-left"),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(controlGap),
                ) {
                    PlayerControlButton(
                        { if (state.isEnded) onPlayFromStart() else onTogglePlayPause() },
                        if (state.isPlaying) stringResource(R.string.player_pause) else stringResource(R.string.player_play),
                        // Cinema (Nov 2026): the primary glyph is 36dp; the
                        // 48dp press target stays.
                        iconSize = 36.dp,
                    ) {
                        Icon(
                            painter = painterResource(playPauseIconRes(state.isPlaying)),
                            contentDescription = null,
                            tint = PlayerOnVideo.text,
                        )
                    }
                    // The skips ride seekEnabled, like the scrubber: on a
                    // live stream (or while locked) they dim and do not fire
                    // instead of vanishing — the row stays seven fixed
                    // controls in every context, and a button that can only
                    // no-op never reads as live.
                    PlayerControlButton(
                        { onSeekBy(-10_000) },
                        stringResource(R.string.player_rewind_10),
                        enabled = state.seekEnabled,
                    ) {
                        Icon(
                            painter = painterResource(R.drawable.ic_player_replay_10),
                            contentDescription = null,
                            tint = PlayerOnVideo.text,
                        )
                    }
                    PlayerControlButton(
                        { onSeekBy(10_000) },
                        stringResource(R.string.player_forward_10),
                        enabled = state.seekEnabled,
                    ) {
                        Icon(
                            painter = painterResource(R.drawable.ic_player_forward_10),
                            contentDescription = null,
                            tint = PlayerOnVideo.text,
                        )
                    }
                    // The anchor box records where the volume button sits in
                    // the window, so the slider can float just above it.
                    // PL-19 (player polish): a tap opens the slider now —
                    // tap used to mute only, and the slider hid behind a
                    // long-press nobody discovers. Mute lives inside the
                    // popup; a long-press still opens it too.
                    Box(
                        Modifier.onGloballyPositioned { volumeAnchor = it.boundsInWindow() },
                    ) {
                        PlayerControlButton(
                            { showVolumeSlider = true },
                            if (state.userVolume > 0f) stringResource(R.string.player_volume, volumePercent)
                            else stringResource(R.string.player_volume_muted),
                            onLongClick = { showVolumeSlider = true },
                        ) {
                            if (state.userVolume > 0f) {
                                Icon(
                                    painter = painterResource(R.drawable.ic_player_volume),
                                    contentDescription = null,
                                    tint = PlayerOnVideo.text,
                                )
                            } else {
                                Icon(
                                    painter = painterResource(R.drawable.ic_player_volume_muted),
                                    contentDescription = null,
                                    tint = PlayerOnVideo.text,
                                )
                            }
                        }
                    }
                }
                Spacer(Modifier.weight(1f))
                Row(
                    modifier = Modifier.testTag("player-controls-right"),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(controlGap),
                ) {
                    // Captions/Audio is one fixed slot: it opens the combined
                    // "Audio & Subtitles" sheet, which already carries the
                    // audio-track language switch one tap from the subtitles
                    // (H25) — so this button is the single owner of both,
                    // and the full audio controls stay in More → Audio tracks.
                    PlayerControlButton(
                        { onShowSubtitleSheet() },
                        stringResource(R.string.player_audio_subtitles_title),
                        selected = subtitleActive(state),
                        // Frame-audit P4 (29 Nov 2026): no jade disc here —
                        // the disc + the subtitles glyph (a rectangle with
                        // two lines) read as a ⏸ button in a still frame.
                        // The jade icon tint below stays as the active
                        // signal, the same as the rest of the row.
                        selectedDisc = false,
                    ) {
                        Icon(painterResource(R.drawable.ic_player_subtitles), null, tint = if (subtitleActive(state)) RaddCurrent500 else PlayerOnVideo.text)
                    }
                    PlayerControlButton(
                        { onToggleFullscreen() },
                        if (state.fullscreen) stringResource(R.string.player_exit_fullscreen)
                        else stringResource(R.string.player_fullscreen),
                    ) {
                        if (state.fullscreen) {
                            Icon(
                                painter = painterResource(R.drawable.ic_player_fullscreen_exit),
                                contentDescription = null,
                                tint = PlayerOnVideo.text,
                            )
                        } else {
                            Icon(painterResource(R.drawable.ic_player_fullscreen), null, tint = PlayerOnVideo.text)
                        }
                    }
                    PlayerControlButton(
                        { onShowMoreSheet() },
                        stringResource(R.string.player_more),
                    ) {
                        Icon(
                            painter = painterResource(R.drawable.ic_player_more),
                            contentDescription = null,
                            tint = PlayerOnVideo.text,
                        )
                    }
                }
            }
        }
        // Volume slider (P1-15, audit B-18; PL-19 player polish): an inline
        // vertical slider floating just above the volume button, with the %
        // in words, so the exact level is reachable without the gesture —
        // and without a dialog blocking the video. Dragging writes straight
        // to the same setUserVolume the gesture uses, so mute remembers the
        // restore point. The 0–200% boost is gone from here: it lives in
        // Settings → Audio now (P1-15, audit B-18), with its warning.
        // PL-19: tap opens this now (it used to mute only), so the popup
        // carries the mute toggle itself as its bottom row, and closes
        // itself 2.5 s after the last change — a tap-opened popup must not
        // linger until the viewer dismisses it by hand.
        //
        // The slider is a horizontal M3 Slider rotated -90°: the layout
        // stays 160dp wide (requiredWidth, so the 48dp card never squeezes
        // it), the draw turns it vertical with max at the top, and the
        // graphics-layer rotation maps a vertical drag onto the slider's
        // own axis. The card is a fixed 64×272dp — widened from 56dp so
        // the mute row below is a full 48dp target — anchored on the volume
        // button's window position; a tap outside (or back) dismisses it.
        if (showVolumeSlider) {
            // PL-19: the 2.5 s auto-dismiss — keyed on the level too, so a
            // drag restarts the clock and the popup never closes mid-drag.
            LaunchedEffect(showVolumeSlider, state.userVolume) {
                delay(2500)
                showVolumeSlider = false
            }
            val anchor = volumeAnchor
            if (anchor != null) {
                val density = LocalDensity.current
                val popupWidthPx = with(density) { 64.dp.roundToPx() }
                val popupHeightPx = with(density) { 272.dp.roundToPx() }
                val popupLeft = (anchor.center.x - popupWidthPx / 2f)
                    .roundToInt().coerceAtLeast(0)
                val popupTop = (anchor.top - popupHeightPx - with(density) { 8.dp.roundToPx() })
                    .roundToInt().coerceAtLeast(0)
                Popup(
                    alignment = Alignment.TopStart,
                    offset = IntOffset(popupLeft, popupTop),
                    onDismissRequest = { showVolumeSlider = false },
                ) {
                    Surface(
                        color = Color.Black.copy(alpha = 0.85f),
                        shape = RoundedCornerShape(16.dp),
                        modifier = Modifier.size(width = 64.dp, height = 272.dp),
                    ) {
                        Column(
                            Modifier.padding(vertical = 12.dp),
                            horizontalAlignment = Alignment.CenterHorizontally,
                        ) {
                            // Robo run 4: this level line says "Volume 100%"
                            // — and so does the HUD toast — so the two read
                            // identically. The slider announces itself as a
                            // level ("Volume level, 100 percent") while the
                            // paint stays the short "Volume 100%".
                            val volumeLevelSpoken = stringResource(
                                R.string.player_volume_level,
                                volumePercent,
                            )
                            Text(
                                stringResource(R.string.player_volume, volumePercent),
                                modifier = Modifier.semantics {
                                    contentDescription = volumeLevelSpoken
                                },
                                color = PlayerOnVideo.text,
                                fontSize = brandSp(12),
                                fontWeight = FontWeight.SemiBold,
                                maxLines = 1,
                            )
                            Spacer(Modifier.height(8.dp))
                            Box(
                                Modifier.size(width = 48.dp, height = 160.dp),
                                contentAlignment = Alignment.Center,
                            ) {
                                Slider(
                                    value = state.userVolume,
                                    onValueChange = { onSetUserVolume(it) },
                                    valueRange = 0f..1f,
                                    modifier = Modifier
                                        .requiredWidth(160.dp)
                                        .rotate(-90f),
                                )
                            }
                            Spacer(Modifier.height(4.dp))
                            // PL-19: the mute toggle — tap used to be the
                            // only mute, and it is still here, at the
                            // bottom of the slider it used to hide. Muting
                            // keeps the restore point (see setUserVolume),
                            // so unmuting returns to the level it had.
                            // Spacious pass: the mute row is a full 48dp
                            // target now, not 32dp.
                            TextButton(
                                onClick = { onToggleMute() },
                                modifier = Modifier.heightIn(min = MinControlTarget),
                                contentPadding = PaddingValues(horizontal = 4.dp, vertical = 0.dp),
                            ) {
                                Text(
                                    stringResource(
                                        if (state.userVolume > 0f) R.string.player_mute
                                        else R.string.player_unmute,
                                    ),
                                    color = PlayerOnVideo.text,
                                    fontSize = brandSp(12),
                                    maxLines = 1,
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}

private fun subtitleActive(state: PlayerUiState) =
    state.selectedSubtitleId != null || state.customSubtitleLoaded != null ||
        state.nativeExternals.isNotEmpty()

/**
 * The word the subtitles control speaks: which text is loaded, or an honest "off". Internal
 * so `PlayerControlSemanticsTest` can assert a named control is never rendered nameless.
 * Video-audit #17 (27 Nov 2026): a subtitle track's label gets the same treatment as audio —
 * the real language when it has one, never a raw muxer id ("sub_0"). A track with nothing
 * printable keeps its own label rather than reading "Off" while subtitles are on.
 */
internal fun subtitleStatusLabel(state: PlayerUiState, offWord: String): String =
    state.customSubtitleLoaded
        ?: state.selectedSubtitleId?.let { id ->
            state.subtitleTracks.firstOrNull { it.id == id }?.let { track ->
                AudioTrackMatcher.displayAudioName(track.language, track.label) ?: track.label
            }
        }
        ?: offWord

/**
 * P9 (round 2) — the X-Ray context line: episode, rung, audio track,
 * subtitle track, joined with middots. Any part that is blank is
 * omitted — a missing track is never invented, and a movie (no episode
 * label) never prints an episode. The episode label arrives already
 * formatted from the player_episode_label string resource —
 * user-visible words live in strings.xml, never in code.
 */
internal fun xrayContextLine(
    episodeLabel: String?,
    quality: String?,
    audio: String?,
    subtitle: String?,
): String = listOfNotNull(
    episodeLabel?.takeIf { it.isNotBlank() },
    quality?.takeIf { it.isNotBlank() },
    audio?.takeIf { it.isNotBlank() },
    subtitle?.takeIf { it.isNotBlank() },
).joinToString(" · ")

/**
 * P10 (round 2) — the zoom reset chip. Pinch is the only on-screen path
 * out of ZOOM today, and it is not discoverable; while zoomed, this chip
 * is the one visible tap back to Fit. The screen composes it only while
 * the aspect is not FIT, the player is not locked, and Ghost mode is
 * off — the chip itself never decides visibility.
 */
@Composable
internal fun ZoomResetChip(
    onReset: () -> Unit,
    modifier: Modifier = Modifier,
) {
    // stringResource is a @Composable call — it cannot run inside the
    // semantics block below (not a @Composable context), so the
    // description is read here, in the composable body.
    val resetDescription = stringResource(R.string.player_zoom_reset)
    // Round 6: the chip presses with the same default-effects spring +
    // haptic tick as the other controls — until now it pressed with no
    // scale and no tick. The clickable keeps no ripple (borderless
    // chip), but shares its interaction source with pressScale so the
    // scale tracks the real press state.
    val interactionSource = remember { MutableInteractionSource() }
    Surface(
        color = Color.Black.copy(alpha = 0.55f),
        shape = RoundedCornerShape(16.dp),
        modifier = modifier
            .semantics { contentDescription = resetDescription }
            // Spacious pass: the chip is a full 48dp target now — the old
            // ~28dp chip (12/6dp padding on 12sp text) was the second
            // sub-48dp target this pass fixes. The corner seat is unchanged.
            .heightIn(min = MinControlTarget)
            .pressScale(interactionSource)
            .clickable(
                interactionSource = interactionSource,
                indication = null,
                role = Role.Button,
                onClick = onReset,
            ),
    ) {
        PressHaptics(interactionSource)
        Text(
            text = AspectMode.FIT.label,
            color = Color.White,
            fontSize = brandSp(12),
            modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp),
        )
    }
}
