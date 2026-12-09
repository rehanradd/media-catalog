package com.raddstream.app.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.DialogProperties
import com.raddstream.app.R
import com.raddstream.app.player.HandoffWhy
import com.raddstream.app.player.StartDeadline
import com.raddstream.app.player.StartPhase
import com.raddstream.app.ui.components.RaddDialogTitle
import com.raddstream.app.ui.theme.RaddCoral400
import com.raddstream.app.ui.theme.RaddCurrent500
import com.raddstream.app.ui.theme.RaddHudPillIdle
import com.raddstream.app.ui.theme.RaddPlayerDialog
import com.raddstream.app.ui.theme.RaddPlayerStage
import com.raddstream.app.ui.theme.brandSp


@Composable
internal fun StartNoticeCard(
    phase: StartPhase,
    title: String?,
    slowHint: Boolean = false,
    rungLabel: String? = null,
    attemptLabel: String? = null,
    // P-3: milliseconds since the load was requested (Play press) — the
    // elapsed line counts from here, so the resolve wait is counted too.
    waitElapsedMs: Long = 0,
    // 26: the three-step progress story — the viewer always knows what the wait
    // is for: finding the best version, then finding the video, then buffering. When the
    // caller passes a step label it replaces the phase's generic label.
    stepLabel: String? = null,
    onRetry: (() -> Unit)? = null,
    onTryAnother: (() -> Unit)? = null,
    // App-design audit #2: the wait is never a trap — Cancel returns to
    // the detail screen at any point, even before the 8-second actions.
    onCancel: (() -> Unit)? = null,
) {
    val label = stepLabel ?: phase.label
    val spoken = if (title.isNullOrBlank()) label else stringResource(R.string.player_notice_spaced, label, title)
    // PL-5 (player polish): the card grows while the viewer waits — the hint
    // arrives ~2 s, the actions ~8 s, the elapsed line ~10 s — so on a short
    // landscape screen it can outgrow the frame. The cap keeps it inside the
    // screen (32 dp of air top and bottom, never below 200 dp or above
    // 320 dp); the Column already scrolls, so a capped card scrolls
    // instead of growing.
    val screenHeightDp = LocalConfiguration.current.screenHeightDp
    val cardMaxHeight = (screenHeightDp.dp - 32.dp).coerceIn(200.dp, 320.dp)
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
        // LC-1: the notice floats over the live video frame, so it gets its own
        // solid plate — bare white over a bright frame was ~1:1. Robo run 7
        // flagged the notice's title at 1.06:1: the old plate was RaddHudCard,
        // black at 60% — over a bright frame it composites to mid-grey, and
        // the 65%-white title on that mid-grey is ~3.5:1, under the 4.5:1
        // floor (the old ">= 7:1 over any frame" only holds for full white).
        // The plate is now the solid stage colour and the title is full
        // white, so the reading no longer depends on the frame behind it.
        // The plate never animates with the chrome fade: it is either up, or
        // it is gone.
        Surface(
            color = RaddPlayerStage,
            shape = RoundedCornerShape(24.dp),
            modifier = Modifier
                .padding(horizontal = 24.dp, vertical = 16.dp)
                .widthIn(max = 420.dp)
                .heightIn(max = cardMaxHeight),
        ) {
            Column(
                horizontalAlignment = Alignment.CenterHorizontally,
                modifier = Modifier
                    .verticalScroll(rememberScrollState())
                    .padding(horizontal = 20.dp, vertical = 16.dp)
                    .semantics(mergeDescendants = true) { contentDescription = spoken },
            ) {
            PlayerLoadingIndicator()
            Spacer(Modifier.height(14.dp))
            Text(
                label,
                color = Color.White,
                // The mockup's "Finding your video…" is the card's bold
                // headline, not body text.
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.Bold,
                textAlign = TextAlign.Center,
            )
            // The finding card's reassurance (Stitch popups mockup): while
            // the wait is still finding — the best version, then the video —
            // say what it is doing. Buffering is past finding, so the line
            // does not follow it there.
            if (label == stringResource(R.string.player_step_finding) ||
                label == stringResource(R.string.player_step_warming)
            ) {
                Spacer(Modifier.height(4.dp))
                Text(
                    stringResource(R.string.player_finding_note),
                    color = Color.White.copy(alpha = 0.6f),
                    style = MaterialTheme.typography.bodySmall,
                    textAlign = TextAlign.Center,
                )
            }
            if (!title.isNullOrBlank()) {
                Spacer(Modifier.height(4.dp))
                Text(
                    title,
                    // Robo run 7: the 65%-white title on the old translucent
                    // plate read 1.06:1. Full white on the solid plate.
                    color = Color.White,
                    style = MaterialTheme.typography.bodySmall,
                    fontWeight = FontWeight.Medium,
                    textAlign = TextAlign.Center,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            // Session 121 (P-36): which copy is being tried, out of how many — the
            // wait reads as progress through the failover ladder, not a freeze.
            if (!attemptLabel.isNullOrBlank()) {
                Spacer(Modifier.height(4.dp))
                Text(
                    attemptLabel,
                    // Robo run 7: 60% white on the old plate was under the
                    // floor over a bright frame. 85% is the floor the audit
                    // allows for these sub-lines.
                    color = Color.White.copy(alpha = 0.85f),
                    style = MaterialTheme.typography.bodySmall,
                    textAlign = TextAlign.Center,
                )
            }
            // The soft hint (§5 P5, past two seconds): the wait is normal, and here is
            // which rung is being found — so a long start reads as work, not a freeze.
            if (slowHint) {
                Spacer(Modifier.height(8.dp))
                Text(
                    stringResource(R.string.player_start_slow),
                    color = Color.White.copy(alpha = 0.85f),
                    style = MaterialTheme.typography.bodySmall,
                    textAlign = TextAlign.Center,
                )
                if (!rungLabel.isNullOrBlank()) {
                    Spacer(Modifier.height(2.dp))
                    Text(
                        stringResource(R.string.player_quality_label, rungLabel),
                        // Robo run 7: same as the attempt line above — 60%
                        // white was under the floor over a bright frame.
                        color = Color.White.copy(alpha = 0.85f),
                        style = MaterialTheme.typography.bodySmall,
                        textAlign = TextAlign.Center,
                    )
                }
            }
            // P-3: the 20 s wait is narrated but showed no elapsed time. The
            // line counts from the request (Play press), so the resolve wait
            // is counted too — and it stands on its own threshold (past ten
            // seconds), not inside the slow-hint block, because the stage
            // clock starts at the URL and the resolve runs before it.
            val elapsedLine = StartDeadline.formatWaitElapsed(rungLabel, waitElapsedMs)
            if (elapsedLine != null) {
                Spacer(Modifier.height(4.dp))
                Text(
                    elapsedLine,
                    // Robo run 7: same as the attempt line above — 60%
                    // white was under the floor over a bright frame.
                    color = Color.White.copy(alpha = 0.85f),
                    style = MaterialTheme.typography.bodySmall,
                    textAlign = TextAlign.Center,
                )
            }
            // The actions (§5 P5, past eight seconds): retry the same attempt, or jump to
            // the next version now instead of waiting for the silent failover to get there.
            // D-40: real buttons, not plain green text links — a press target the
            // viewer can see is a press target the viewer will find.
            if (onRetry != null || onTryAnother != null || onCancel != null) {
                Spacer(Modifier.height(12.dp))
                @OptIn(ExperimentalLayoutApi::class)
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(10.dp, Alignment.CenterHorizontally),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    onRetry?.let {
                        OutlinedButton(onClick = it, modifier = Modifier.heightIn(min = MinControlTarget)) {
                            Text(stringResource(R.string.player_retry), color = Color.White)
                        }
                    }
                    onTryAnother?.let {
                        // The mockup's dark pill, not an outline: this is
                        // the card's one action, and the pill is the shape
                        // the viewer is meant to find.
                        Button(
                            onClick = it,
                            colors = ButtonDefaults.buttonColors(
                                containerColor = RaddHudPillIdle,
                                contentColor = Color.White,
                            ),
                            shape = RoundedCornerShape(28.dp),
                            modifier = Modifier.heightIn(min = MinControlTarget),
                        ) {
                            Text(stringResource(R.string.player_start_try_another), color = Color.White)
                        }
                    }
                    onCancel?.let {
                        TextButton(onClick = it, modifier = Modifier.heightIn(min = MinControlTarget)) {
                            Text(stringResource(R.string.player_cancel), color = Color.White)
                        }
                    }
                }
            }
            }
        }
    }
}

/**
 * How tall the give-up card's action stack may grow before it scrolls.
 * Four and a half 48dp actions: on a ~360dp landscape screen the icon,
 * title and text above the stack leave about this much room, so the
 * stack scrolls instead of pushing the dialog off the bottom edge.
 * "Keep waiting" is a fixed footer below the stack (PL-6), never one
 * of the scrolling items. See the confirmButton note in [GiveUpCard].
 */
private val GiveUpActionsMaxHeight = 216.dp

/**
 * Screenshot pass 3 (30 Nov 2026): the give-up dialog's header reserve —
 * icon + title + one text line + the dialog's own chrome, worst case
 * (two-line title, two-line message). The actions cap is the screen
 * height minus this reserve, so the dialog can never outgrow a short
 * landscape screen. 248dp: 32 icon + ~16 gaps + ~56 title + ~40 text +
 * ~48 dialog padding + ~56 dialog margins and breathing room.
 */
private val GiveUpDialogHeaderReserve = 248.dp

/**
 * PL-6 (player polish): the fixed "Keep waiting" footer's height — the
 * scrollable stack's cap shrinks by exactly this, so the dialog can
 * never outgrow a short landscape screen even with the footer pinned.
 */
private val GiveUpKeepWaitingFooterHeight = 48.dp

/** The actions cap never shrinks below one action and a peek. The footer carries "Keep waiting" now (PL-6), so the stack's floor only has to hold the first recovery — and system Back is a second way out. */
private val GiveUpActionsMinHeight = 72.dp

@Composable
internal fun GiveUpCard(
    message: String,
    why: HandoffWhy,
    onRetry: () -> Unit,
    onExternal: () -> Unit,
    onDismiss: () -> Unit,
    onBackToDetails: () -> Unit,
    onTryAnother: (() -> Unit)? = null,
    /**
     * REA #4: the "Play Something" shuffle — a different title from the
     * "For you" pool. Null when the ranker has no row, so the card never
     * offers a shuffle with nothing behind it.
     */
    onPlaySomething: (() -> Unit)? = null,
    // NAV-4: an expired shared link gets its own way home. Only the expired
    // card shows it — the other failures already have their own way out.
    onHomeClick: (() -> Unit)? = null,
) {
    // PL-13 (Session 114): dismissing this card must leave the player — a failed
    // play must never trap the viewer. PL-6 (player polish): Back and an
    // outside tap now dismiss the card too (onDismissRequest =
    // onBackToDetails, the same exit the screen-level back handler and
    // the "Back to details" action use), so the exits are reachable
    // without scrolling on a short landscape screen. The card's own
    // "Keep waiting" stays the only way to stay.
    AlertDialog(
        onDismissRequest = onBackToDetails,
        properties = DialogProperties(
            dismissOnBackPress = true,
            dismissOnClickOutside = true,
        ),
        // Cinema (Nov 2026): the dialog reads as a surface, not a slab on
        // black — the tonal container is the surface; the 1dp outline is gone.
        containerColor = RaddPlayerDialog,
        icon = {
            // Session 121 (P-34): the logo-mark is the brand loader's job, not an
            // error's — a failure gets a warning triangle in the same coral the
            // connection-error card already uses, so the two failure states agree.
            Icon(
                painterResource(R.drawable.ic_action_warning),
                contentDescription = null,
                tint = RaddCoral400,
                modifier = Modifier.size(32.dp),
            )
        },
        title = {
            // D-2: one dialog title style everywhere — display family,
            // semibold, 20sp — not the thin 16sp face this card used.
            RaddDialogTitle(
                text = when (why) {
                    HandoffWhy.DOWNLOAD_ONLY -> stringResource(R.string.player_giveup_download_only)
                    HandoffWhy.NO_CANDIDATE_LEFT -> stringResource(R.string.player_giveup_no_candidate)
                    HandoffWhy.START_TIMEOUT -> stringResource(R.string.player_giveup_timeout)
                    // NAV-4: an expired version is not a generic error — it
                    // says so, plainly, in the title.
                    HandoffWhy.EXPIRED_LINK -> stringResource(R.string.player_giveup_expired)
                    // Salaar: a rung the server refused is VIP-only — say so,
                    // plainly, in the title.
                    HandoffWhy.GATE_REFUSED -> stringResource(R.string.player_giveup_gate_refused)
                    // Batch C (2026-11-14, 429-storm audit): the per-IP play
                    // bucket is full — the server asked the app to wait.
                    HandoffWhy.RATE_LIMITED -> stringResource(R.string.player_giveup_rate_limited)
                    // Mid-play stall watchdog (9 Dec 2026): the playhead
                    // made no progress for thirty seconds on every copy
                    // tried — say so plainly, not "nothing playable".
                    HandoffWhy.STALLED -> stringResource(R.string.player_giveup_stalled)
                },
                color = Color.White,
            )
        },
        // Popup cleanup (26 Nov 2026): title + one-line message only. The
        // second body paragraph (the per-cause "why") is gone — at the
        // moment a play has just failed, "what now" (the actions below)
        // matters and the diagnosis does not. The message itself is
        // unchanged, and every action stays.
        text = {
            Text(message, color = Color.White.copy(alpha = 0.85f), fontSize = brandSp(14))
        },
        // Session 120: five actions in one horizontal row overflowed a 360 dp
        // phone — AlertDialog lays its two button slots side by side, so
        // "Open with another player" wrapped onto four lines ("Open / with /
        // anothe / r") and "Close" printed over its final letter. All five
        // actions stack vertically instead, each full width, so every one is
        // fully visible and tappable no matter which subset is offered.
        // The dismiss slot stays empty: "Back to details" and "Close" are
        // actions in the same stack, not a second row fighting for width.
        // Samsung RTL retest (Issue 7): the player forces landscape, so
        // this dialog is short — up to six full-width 48dp actions plus
        // icon, title and one text line can exceed a ~360dp landscape
        // screen, and the lower actions ("Back to details", "Keep
        // waiting") fell off the bottom edge. PL-6 (player polish):
        // Back and an outside tap now dismiss the card (exit to
        // details), and "Keep waiting" is a fixed footer — the exits no
        // longer sit below the fold.
        // The stack scrolls inside a cap, so every action stays reachable
        // on a short screen; on a tall one the cap never binds and the
        // list shows whole, exactly as before.
        //
        // Screenshot pass 3 (30 Nov 2026): the cap above was fixed at
        // 216dp, so on a ~411dp landscape screen the dialog still
        // overflowed — "Keep waiting" was clipped in the pass screenshot.
        // The cap is screen-height-aware now: the header (icon + title +
        // text + dialog chrome, ~248dp worst case) is reserved first and
        // the actions take the rest, never below 72dp (one action +
        // a peek) and never above the old 216dp. On a tall portrait
        // screen the cap never binds; on a short landscape screen the
        // stack scrolls inside a cap the dialog can actually fit.
        confirmButton = {
            // PL-6 (player polish): the footer reserves its own 48 dp, so
            // the scrollable stack's cap shrinks by exactly that — the
            // dialog can never outgrow a short landscape screen, and
            // "Keep waiting" is pinned below the stack instead of being
            // the last item one scroll away.
            val actionsCap = (
                LocalConfiguration.current.screenHeightDp.dp -
                    GiveUpDialogHeaderReserve - GiveUpKeepWaitingFooterHeight
                ).coerceIn(GiveUpActionsMinHeight, GiveUpActionsMaxHeight)
            // Audit Q8 (Dec 2026): the capped stack scrolled silently — on a short
            // landscape screen the third action ("Try another version") was cut
            // mid-glyph with no cue that more waited below. A "Scroll for more" cue
            // floats over the bottom of the stack while there is more below (the
            // DisclaimerDialog F13 pattern), over a fade into the dialog colour so
            // the cut action reads as "more below" instead of "broken". It overlays
            // the stack, so it adds no height to the dialog; the cue itself takes
            // no taps (no clickable), so the action beneath it stays tappable.
            val scrollState = rememberScrollState()
            Column(Modifier.fillMaxWidth()) {
            Box(
                Modifier.fillMaxWidth(),
            ) {
                Column(
                    Modifier
                        .fillMaxWidth()
                        .heightIn(max = actionsCap)
                        .verticalScroll(scrollState),
                ) {
                // Session 121 (P-33): five green buttons shout at once, so the two
                // recoveries that end the failure (retry the same print, or leave
                // for the title) stay green and the two alternates read as
                // secondary white; the dismiss stays the quietest white.
                // P7 (player fixes, verify-first): the card already had the S4
                // bones — error icon, per-cause title + one-line message,
                // landscape-safe scrolling action stack — and the one breach
                // was the Retry: jade text where the error family puts a
                // filled pill. Retry is the pill now; the alternates stay
                // quiet text rows, so one action reads as the way out.
                Button(
                    onClick = onRetry,
                    colors = ButtonDefaults.buttonColors(
                        containerColor = RaddCurrent500,
                        contentColor = Color.Black,
                    ),
                    shape = RoundedCornerShape(28.dp),
                    modifier = Modifier.fillMaxWidth().heightIn(min = MinControlTarget),
                ) {
                    Text(
                        stringResource(R.string.player_retry),
                        fontWeight = FontWeight.SemiBold,
                    )
                }
                // Screenshot pass 3 (30 Nov 2026): "Back to details" is
                // second now, not fifth. The pass showed the viewer
                // stranded on the card: the way out sat below the fold
                // on a short landscape screen, after three alternates
                // the viewer does not need first. Retry (try again here)
                // and Back to details (leave for the title) are the two
                // recoveries that end the failure; the alternates follow.
                TextButton(onClick = onBackToDetails, modifier = Modifier.fillMaxWidth()) {
                    Text(stringResource(R.string.player_back_to_details), color = RaddCurrent500)
                }
                onTryAnother?.let {
                    TextButton(onClick = it, modifier = Modifier.fillMaxWidth()) {
                        Text(
                            stringResource(R.string.player_start_try_another),
                            color = Color.White.copy(alpha = 0.85f),
                        )
                    }
                }
                // REA #4: this title will not play — a different title from
                // the "For you" pool is the way out that still ends in
                // playback. A secondary white action like Try Another, not
                // the green recovery: retrying this title stays primary.
                onPlaySomething?.let {
                    TextButton(onClick = it, modifier = Modifier.fillMaxWidth()) {
                        Text(
                            stringResource(R.string.player_play_something),
                            color = Color.White.copy(alpha = 0.85f),
                        )
                    }
                }
                TextButton(onClick = onExternal, modifier = Modifier.fillMaxWidth()) {
                    Text(
                        stringResource(R.string.player_open_external),
                        color = Color.White.copy(alpha = 0.85f),
                    )
                }
                // NAV-4: the expired card's way home — a shared link that died
                // should not strand the viewer on a dead card.
                if (why == HandoffWhy.EXPIRED_LINK) {
                    onHomeClick?.let { goHome ->
                        TextButton(onClick = goHome, modifier = Modifier.fillMaxWidth()) {
                            Text(stringResource(R.string.player_home), color = RaddCurrent500)
                        }
                    }
                }
                }
                // Audit Q8: the scroll cue — shown only while there is more below,
                // so a short stack never shows a cue it does not need.
                if (scrollState.canScrollForward) {
                    Row(
                        modifier = Modifier
                            .align(Alignment.BottomCenter)
                            .fillMaxWidth()
                            .background(
                                Brush.verticalGradient(
                                    colors = listOf(Color.Transparent, RaddPlayerDialog),
                                ),
                            )
                            .padding(top = 12.dp, bottom = 4.dp),
                        horizontalArrangement = Arrangement.Center,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            stringResource(R.string.player_scroll_for_more),
                            style = MaterialTheme.typography.labelSmall,
                            color = Color.White.copy(alpha = 0.85f),
                        )
                        Icon(
                            painterResource(R.drawable.ic_action_keyboard_arrow_down),
                            contentDescription = null,
                            tint = Color.White.copy(alpha = 0.85f),
                            modifier = Modifier.size(16.dp),
                        )
                    }
                }
            }
            // PL-6: "Keep waiting" is a fixed footer below the scrollable
            // stack, not its last item — on a short landscape screen the
            // exits stay reachable without scrolling. Session 121 (P-19):
            // "Close" said nothing about what happens next — this button
            // dismisses the card and keeps waiting on the slow link, so it
            // says so.
            TextButton(
                onClick = onDismiss,
                modifier = Modifier.fillMaxWidth().heightIn(min = MinControlTarget),
            ) {
                Text(stringResource(R.string.player_keep_waiting), color = Color.White.copy(alpha = 0.7f))
            }
            }
        },
        dismissButton = {},
    )
}
