package com.raddstream.app.ui.screens

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.ExitTransition
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.snap
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.scaleIn
import androidx.compose.animation.scaleOut
import androidx.compose.animation.slideInVertically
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
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.SwipeToDismissBox
import androidx.compose.material3.SwipeToDismissBoxValue
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.pulltorefresh.rememberPullToRefreshState
import androidx.compose.material3.rememberSwipeToDismissBoxState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.platform.LocalInspectionMode
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import com.raddstream.app.R
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import com.raddstream.app.data.cache.RetryPolicy
import com.raddstream.app.data.downloads.DeviceDownload
import com.raddstream.app.data.downloads.DeviceDownloadPauseKind
import com.raddstream.app.data.downloads.DeviceDownloadState
import com.raddstream.app.data.downloads.DownloadSpeed
import com.raddstream.app.images.ImageSurface
import com.raddstream.app.ui.components.CatalogImage
import com.raddstream.app.ui.components.DownloadsSkeleton
import com.raddstream.app.ui.components.EmptyState
import com.raddstream.app.ui.components.ImageFallbackCard
import com.raddstream.app.ui.components.UserWords
import com.raddstream.app.ui.components.rememberReduceMotion
import com.raddstream.app.ui.theme.PressHaptics
import com.raddstream.app.ui.theme.RaddMotion
import com.raddstream.app.ui.theme.RaddTokens
import com.raddstream.app.ui.theme.pressScale
import com.raddstream.app.ui.components.isWhiteLogoArt
import com.raddstream.app.viewmodel.DownloadRow
import com.raddstream.app.viewmodel.displayDownloadTitle
import com.raddstream.app.viewmodel.DownloadsViewModel
import com.raddstream.app.viewmodel.KeepState
import com.raddstream.app.viewmodel.KeepRoute
import com.raddstream.app.viewmodel.KeptItem
import com.raddstream.app.data.cache.KeepsBudgetStatus
import com.raddstream.app.viewmodel.StorageInfo
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DownloadsScreen(
    onBackClick: () -> Unit,
    onPlay: (KeptItem) -> Unit = {},
    onPlayLocal: (uri: String, title: String) -> Unit = { _, _ -> },
    onOpenLocalFiles: () -> Unit = {},
    // Phase 4 (Downloads #4): a VIP-gated keep offers an upgrade path.
    onOpenVipUpgrade: () -> Unit = {},
    // Phase 4 (Downloads #14): the empty state's action goes to browsable
    // content (Search), not back to wherever the viewer came from.
    onBrowseClick: () -> Unit = onBackClick,
    viewModel: DownloadsViewModel = hiltViewModel(),
) {
    val state by viewModel.uiState.collectAsState()
    // A keep tap has to ask the engine a question before it can navigate, and navigation is a
    // side effect — so it runs on the composition's own scope and dies with the screen.
    val clicks = rememberCoroutineScope()
    // D15: a completion ticks the haptic the moment a download finishes —
    // the notice itself is announced by the status row's live region (D20).
    val haptics = LocalHapticFeedback.current
    LaunchedEffect(Unit) {
        viewModel.completionEvents.collect {
            haptics.performHapticFeedback(HapticFeedbackType.LongPress)
        }
    }
    // Phase 4 (Downloads #7): a queued device row names its place in line —
    // 1-based among queued device rows, in list order.
    val queuedDevicePositions: Map<String, Int> = state.allDownloads
        .filterIsInstance<DownloadRow.Device>()
        .filter { it.download.state == DeviceDownloadState.QUEUED }
        .mapIndexed { index, row -> row.download.id to index + 1 }
        .toMap()
    // P2-12 (audit B-43): the rows' entered set — the My List pattern
    // (MyListScreen, round 6 §4), copied exactly: the set lives here,
    // above the LazyColumn, so a row that scrolls out and back finds its
    // key already in the set and renders settled instead of replaying its
    // stagger. Session-scoped: a new download is a new key, so it still
    // staggers in on arrival, and rows already on screen never re-animate
    // when the list shifts.
    var enteredRowKeys by remember { mutableStateOf(setOf<String>()) }

    Scaffold(
        containerColor = MaterialTheme.colorScheme.background,
        topBar = {
            TopAppBar(
                // D18: the screen title is a display-bold headline, not a
                // default-weight title.
                title = { Text("Downloads", style = MaterialTheme.typography.headlineSmall) },
                navigationIcon = {
                    IconButton(onClick = onBackClick) {
                        Icon(
                            painter = painterResource(R.drawable.ic_action_arrow_left),
                            contentDescription = "Back",
                        )
                    }
                },
                actions = {
                    IconButton(onClick = viewModel::refresh) {
                        Icon(
                            painter = painterResource(R.drawable.ic_action_refresh),
                            // D13: refresh re-reads storage AND re-emits the
                            // lists now, so the label says what it does.
                            contentDescription = "Refresh downloads",
                        )
                    }
                },
            )
        },
    ) { contentPadding ->
        // D19: pull-to-refresh — the same refresh the top-bar button runs.
        // Round 6: the indicator is a tonal circle whose scale and alpha
        // ride the expressive spatial/effects springs as the finger drags —
        // the M3 default snaps, this one eases in and out. Invisible at
        // rest (distanceFraction 0), so the goldens are unaffected;
        // reduced motion snaps it in instead. While refreshing the target
        // is 1f, so the spinner stays fully visible for the whole refresh
        // even after the finger lifts.
        val pullState = rememberPullToRefreshState()
        val reduceMotion = rememberReduceMotion()
        PullToRefreshBox(
            isRefreshing = state.isRefreshing,
            onRefresh = viewModel::refresh,
            state = pullState,
            indicator = {
                val pullTarget = if (state.isRefreshing) 1f else pullState.distanceFraction
                val pullFraction by animateFloatAsState(
                    targetValue = pullTarget,
                    animationSpec = if (reduceMotion) snap() else RaddMotion.defaultSpatial(),
                    label = "pullScale",
                )
                val pullAlpha by animateFloatAsState(
                    targetValue = pullTarget,
                    animationSpec = if (reduceMotion) snap() else RaddMotion.defaultEffects(),
                    label = "pullAlpha",
                )
                if (pullFraction > 0f) {
                    Box(
                        modifier = Modifier
                            .align(Alignment.TopCenter)
                            .graphicsLayer {
                                scaleX = pullFraction
                                scaleY = pullFraction
                                alpha = pullAlpha
                            },
                    ) {
                        Surface(
                            shape = CircleShape,
                            color = MaterialTheme.colorScheme.surfaceContainerHigh,
                            tonalElevation = 4.dp,
                            shadowElevation = 4.dp,
                        ) {
                            Box(
                                modifier = Modifier.size(40.dp),
                                contentAlignment = Alignment.Center,
                            ) {
                                if (state.isRefreshing) {
                                    CircularProgressIndicator(
                                        modifier = Modifier.size(28.dp),
                                        color = MaterialTheme.colorScheme.primary,
                                        trackColor = MaterialTheme.colorScheme.surfaceVariant,
                                        strokeWidth = 3.dp,
                                    )
                                } else {
                                    CircularProgressIndicator(
                                        progress = { pullState.distanceFraction },
                                        modifier = Modifier.size(28.dp),
                                        color = MaterialTheme.colorScheme.primary,
                                        trackColor = MaterialTheme.colorScheme.surfaceVariant,
                                        strokeWidth = 3.dp,
                                    )
                                }
                            }
                        }
                    }
                }
            },
            modifier = Modifier.fillMaxSize().padding(contentPadding),
        ) {
        LazyColumn(
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(RaddTokens.Space.Gutter),
            // Spacious pass (7 Dec 2026): the list gap tightens 16→8dp —
            // the 16dp outer gutter stays, the rows sit closer together.
            verticalArrangement = Arrangement.spacedBy(RaddTokens.Space.Sm),
        ) {
            item { StorageCard(state.storage, keepsBudget = state.keepsBudget, onFreeUpSpace = viewModel::freeUpSpace) }
            item { LocalFilesEntry(onOpenLocalFiles) }
            state.statusMessage?.let { msg ->
                item {
                    // A notice the viewer can clear — and undo, when it names
                    // a sweep deletion. The old plain line persisted until it
                    // was overwritten or the screen died.
                    // D20: the notice row is the screen's polite live region
                    // — a completion or an error is announced to TalkBack
                    // the moment it lands.
                    Row(
                        modifier = Modifier.fillMaxWidth()
                            .semantics { liveRegion = LiveRegionMode.Polite },
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            text = msg,
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.weight(1f),
                        )
                        if (state.canUndoSweep) {
                            // Spacious pass (7 Dec 2026): Undo stays the
                            // notice's primary action, but as a compact
                            // text button — 48dp target, no extra
                            // horizontal padding.
                            TextButton(
                                onClick = viewModel::undoSweep,
                                modifier = Modifier
                                    .heightIn(min = 48.dp)
                                    .semantics { contentDescription = "Undo delete" },
                                contentPadding = PaddingValues(0.dp),
                            ) {
                                Text("Undo")
                            }
                        }
                        IconButton(
                            onClick = viewModel::clearStatus,
                            modifier = Modifier.semantics { contentDescription = "Dismiss notice" },
                        ) {
                            Icon(
                                painter = painterResource(R.drawable.ic_action_close),
                                contentDescription = null,
                            )
                        }
                    }
                }
            }

            if (state.isLoading) {
                item { DownloadsSkeleton() }
            }

            if (state.hasAnything) {
                itemsIndexed(
                    state.allDownloads,
                    // P2-12: the row key is [downloadRowKey] — the same
                    // identity the entrance set tracks, so the key and the
                    // set can never drift apart.
                    key = { _, row -> downloadRowKey(row) },
                ) { index, row ->
                    // D16 + D19: a row glides to its new place when the list
                    // changes, and a swipe runs the row's own actions —
                    // pause/resume one way, cancel/delete the other — never
                    // gesture-only, the buttons stay.
                    // Round 6: the entrance stagger — rows fade + rise in
                    // with the expressive spring on load and when a new
                    // download is added; animateItem stays on the outer
                    // wrapper so placement still glides.
                    DownloadRowEntrance(
                        index = index,
                        // P2-12 (audit B-43): the entered-ids set — the
                        // My List pattern. A row that scrolls out and back
                        // finds its key already in the set and renders
                        // settled instead of replaying its stagger.
                        enterId = downloadRowKey(row),
                        enteredIds = enteredRowKeys,
                        onEntered = { enteredRowKeys = enteredRowKeys + it },
                        modifier = Modifier.animateItem(),
                    ) {
                    SwipeableDownloadRow(
                        swipeActions = downloadSwipeActions(row, viewModel),
                    ) {
                    when (row) {
                        is DownloadRow.Device -> DeviceDownloadRow(
                            item = row.download,
                            queuePosition = queuedDevicePositions[row.download.id],
                            isDeferred = row.download.id in state.deferredDownloadIds,
                            onPlay = { row.download.localUri?.let { onPlayLocal(it, row.download.title) } },
                            onPause = { viewModel.pauseDownload(row.download) },
                            onResume = { viewModel.resumeDownload(row.download) },
                            onDownloadNow = { viewModel.downloadNow(row.download) },
                            onRemove = { viewModel.removeDownload(row.download) },
                        )
                        is DownloadRow.Keep -> KeptItemRow(
                            item = row.item,
                            // Local bytes first, the redirector handle only if the engine could not
                            // name a complete file: a keep that is really on the device needs no
                            // network, no resolver round-trip, and no live upstream to play.
                            onPlay = {
                                clicks.launch {
                                    when (val route = viewModel.playRoute(row.item)) {
                                        is KeepRoute.Local -> onPlayLocal(route.uri, row.item.title)
                                        is KeepRoute.Stream -> {
                                            // Batch C: warm the handle in parallel
                                            // with the navigation, so the player
                                            // 302s from the banked answer.
                                            viewModel.warmStreamHandle(route.handle)
                                            onPlay(row.item)
                                        }
                                        KeepRoute.NothingPlayable -> viewModel.reportUnplayable()
                                    }
                                }
                            },
                            onCancel = { viewModel.cancel(row.item) },
                            onRetry = { viewModel.retry(row.item) },
                            onPause = { viewModel.pause(row.item) },
                            onUpgrade = onOpenVipUpgrade,
                        )
                    }
                    }
                    }
                }
            }

            if (!state.hasAnything && !state.isLoading) {
                item {
                    // A4-F7: the empty state wraps its own content instead of
                    // sitting in a fixed 240dp box. Robo v7 (v7-11.png) caught
                    // the old shape half-cutting the "Find something to
                    // download" pill: EmptyState's fillScreen padding (32dp)
                    // left the 240dp box 176dp of room for ~206dp of content
                    // (40dp icon + title + 3-line message + 48dp button), so
                    // the button text clipped at the box edge. Wrapping the
                    // content (fillScreen = false, the F5 My List pattern)
                    // makes the item ~246dp tall and the whole stack —
                    // top bar + storage + local-files + empty state — fits
                    // above the fold on a 360×640dp viewport with room to
                    // spare, whatever the message wraps to.
                    // Spacious pass (7 Dec 2026): the icon shrinks 40→32dp.
                    EmptyState(
                        title = "Nothing downloaded yet",
                        message = "Use the Download button on a movie or episode to watch offline.",
                        icon = {
                            Icon(
                                painter = painterResource(R.drawable.ic_action_download),
                                contentDescription = null,
                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.size(32.dp),
                            )
                        },
                        fillScreen = false,
                        modifier = Modifier.fillMaxWidth(),
                        action = {
                            // Phase 4 (Downloads #14): the way to fill this
                            // screen is one tap away, on browsable content —
                            // not back to wherever the viewer came from.
                            OutlinedButton(
                                onClick = onBrowseClick,
                                modifier = Modifier.heightIn(min = 48.dp),
                            ) { Text("Find something to download") }
                        },
                    )
                }
            }
        }
        }
    }
}

/**
 * P2-12 (audit B-43): the stable identity of a download row — the same
 * string the LazyColumn keys the row by, so the entrance set and the list
 * can never drift apart. A device row is its download id, a keep its item
 * id; the prefix keeps the two kinds distinct.
 */
private fun downloadRowKey(row: DownloadRow): String = when (row) {
    is DownloadRow.Device -> "device-${row.download.id}"
    is DownloadRow.Keep -> "keep-${row.item.id}"
}

/**
 * Round 6 (Downloads): row entrance stagger — the Home rail pattern.
 * Rows enter with a spring stagger (index × 60ms) on load and when a new
 * download is added (a new key gets a fresh entrance; rows already on
 * screen keep their remembered visible state, so they do not re-animate
 * when the list shifts). Fade + short rise on the expressive specs;
 * reduced motion gets a plain fade. Paparazzi renders with a frozen
 * clock, so in inspection mode the entrance is already over and the
 * golden shows what the phone shows after it settles.
 * P2-12 (audit B-43): "remembered visible state" used to mean the
 * wrapper's own local state — which died with the recycled slot, so a
 * row that scrolled out and back replayed its entrance anyway. The
 * visibility now reads the parent's entered set ([enteredIds], the My
 * List pattern), which outlives the slot: once a row's key is in the
 * set, the row renders settled.
 */
@Composable
private fun DownloadRowEntrance(
    index: Int,
    enterId: String,
    enteredIds: Set<String>,
    onEntered: (String) -> Unit,
    modifier: Modifier = Modifier,
    content: @Composable () -> Unit,
) {
    val inInspectionMode = LocalInspectionMode.current
    val reduceMotion = rememberReduceMotion()
    val isEntered = enterId in enteredIds
    LaunchedEffect(enterId) {
        if (inInspectionMode) return@LaunchedEffect
        if (enterId in enteredIds) return@LaunchedEffect
        delay(index * 60L)
        onEntered(enterId)
    }
    AnimatedVisibility(
        visible = isEntered || inInspectionMode,
        enter = fadeIn(
            animationSpec = if (reduceMotion) snap() else RaddMotion.defaultEffects(),
        ) + if (reduceMotion) {
            EnterTransition.None
        } else {
            slideInVertically(
                initialOffsetY = { it / 4 },
                animationSpec = RaddMotion.defaultSpatial(),
            )
        },
        modifier = modifier,
    ) {
        content()
    }
}

@Composable
private fun LocalFilesEntry(onOpenLocalFiles: () -> Unit) {
    // Spacious pass (7 Dec 2026): demoted from a full card to a slim list
    // row — 12dp padding, a 24dp icon, a one-line bodySmall subtitle. The
    // chevron stays: the row still opens the local library in one tap.
    // UI2027: the shared press feedback — the row is a tap target, so a
    // tap scales + ticks like every other row in the app.
    val entrySource = remember { MutableInteractionSource() }
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RaddTokens.Shape.Card)
            .background(MaterialTheme.colorScheme.surface)
            .clickable(interactionSource = entrySource) { onOpenLocalFiles() }
            .pressScale(entrySource)
            .padding(RaddTokens.Space.Md),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(
            painter = painterResource(R.drawable.ic_action_folder),
            contentDescription = null,
            tint = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.size(24.dp),
        )
        Column(
            modifier = Modifier.weight(1f).padding(start = RaddTokens.Space.Md),
        ) {
            Text(
                "Videos on this phone",
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
                color = MaterialTheme.colorScheme.onSurface,
            )
            Text(
                stringResource(R.string.local_library_entry_subtitle),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
        Icon(
            painter = painterResource(R.drawable.ic_action_chevron_right),
            contentDescription = null,
            tint = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
    PressHaptics(entrySource)
}

@Composable
internal fun StorageCard(
    storage: StorageInfo?,
    /** C-5: the user-keeps budget — the card warns once keeps reach 75% of it. */
    keepsBudget: KeepsBudgetStatus? = null,
    onFreeUpSpace: () -> Unit = {},
) {
    // Spacious pass (7 Dec 2026): 12dp padding, 6dp inner gaps, and the
    // wide "How to free space" text button becomes a compact info icon
    // docked at the header's top-right corner — same action, same
    // contentDescription, 48dp target.
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RaddTokens.Shape.Card)
            .background(MaterialTheme.colorScheme.surface)
            .padding(RaddTokens.Space.Md),
        verticalArrangement = Arrangement.spacedBy(RaddTokens.Space.Xxs),
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(RaddTokens.Space.Sm),
        ) {
            Icon(
                painter = painterResource(R.drawable.ic_action_download),
                contentDescription = null,
                tint = MaterialTheme.colorScheme.primary,
                modifier = Modifier.size(20.dp),
            )
            Text(
                text = if (storage == null) {
                    "Device storage"
                } else {
                    "${formatGib(storage.usedBytes)} of ${formatGib(storage.totalBytes)} used"
                },
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
                color = MaterialTheme.colorScheme.onSurface,
                modifier = Modifier.weight(1f),
            )
            if (storage != null) {
                IconButton(
                    // DL-2 (7 Dec 2026): the icon explains how to free
                    // space — it deletes nothing itself, so the label says
                    // what it does instead of promising an action. The old
                    // "Free up space" read as a button that frees space;
                    // tapping it only showed a message.
                    onClick = onFreeUpSpace,
                    modifier = Modifier
                        .size(48.dp)
                        .semantics { contentDescription = "How to free space" },
                ) {
                    Icon(
                        painter = painterResource(R.drawable.ic_action_info),
                        contentDescription = null,
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
        if (storage == null) {
            Text("Storage information unavailable.", style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            return
        }
        LinearProgressIndicator(
            progress = { storage.usedFraction },
            modifier = Modifier.fillMaxWidth(),
            color = if (storage.lowSpace) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.primary,
            trackColor = MaterialTheme.colorScheme.surfaceVariant,
            strokeCap = StrokeCap.Round,
        )
        if (storage.lowSpace) {
            Text(
                "Low space — a download needs room for the whole file.",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.error,
            )
        }
        // C-5: keeps are permanent until the viewer deletes them, and the keeps budget
        // removes the least-watched saved video first when full — say so while there is
        // still room to delete something by hand instead of after it is gone.
        if (keepsBudget?.approachingBudget == true) {
            Text(
                "Saved videos nearly full — ${formatGib(keepsBudget.usedBytes)} of " +
                    "${formatGib(keepsBudget.budgetBytes)} used. When full, the " +
                    "least-watched saved video is removed first.",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.error,
            )
        }
    }
}

// Robo run 9: the print label is painted only when it says something the
// title does not — and it speaks with the title, so two files sharing one
// quality label never speak identically. Internal for the run-9 label test.
//
// Stitch Downloads mockup (2026-11-15): the row is a thumb + title +
// "quality · size" + a jade progress bar with real percent/speed, and icon
// actions on the right (play when finished, pause while downloading, × to
// remove). The status pill is gone — the status line already says the state
// in words, so the pill said it twice.
@Composable
internal fun DeviceDownloadRow(
    item: DeviceDownload,
    queuePosition: Int? = null,
    /** Data Saver mode (Dec 2026): true while this download waits for Wi-Fi. */
    isDeferred: Boolean = false,
    onPlay: () -> Unit,
    onPause: () -> Unit,
    onResume: () -> Unit,
    /** Data Saver mode (Dec 2026): tap-to-override — start a deferred download now. */
    onDownloadNow: () -> Unit = {},
    onRemove: () -> Unit,
) {
    // Frame-audit D3 (29 Nov 2026): a stored title that is only the
    // quality label ("Standard quality") is not a title — the row shows
    // "Untitled download" instead of wearing the quality as a name.
    val cleanTitle = displayDownloadTitle(cleanDownloadTitle(item.title), item.printLabel)
    // D8 + D16: the bar glides between ticks instead of jumping — the
    // displayed share animates to the live one on the expressive spatial
    // spring (round 6: was the 250ms tween, now the MotionScheme spatial
    // spec — the bar springs, eased, as progress updates, not a linear
    // jump per update). Reduced motion: the bar snaps to the live value,
    // no glide.
    val reduceMotion = rememberReduceMotion()
    val inInspectionMode = LocalInspectionMode.current
    val animatedProgress by animateFloatAsState(
        targetValue = item.progress,
        animationSpec = RaddMotion.defaultSpatial(),
        label = "downloadProgress",
    )
    val shownProgress = if (reduceMotion) item.progress else animatedProgress
    // D16: one press source per action — the scale tracks the real press
    // and the haptic ticks once on press-down.
    val playSource = remember { MutableInteractionSource() }
    val pauseSource = remember { MutableInteractionSource() }
    val resumeSource = remember { MutableInteractionSource() }
    val downloadNowSource = remember { MutableInteractionSource() }
    val removeSource = remember { MutableInteractionSource() }
    // UI2027: the card itself is a tap target when the file plays — its
    // own source, so the whole row scales + ticks on press like the
    // buttons inside it.
    val cardSource = remember { MutableInteractionSource() }
    // Spacious pass (7 Dec 2026): the meta line drops the total whenever a
    // bytes/saved line already carries it — downloading (the bytes line),
    // queued/paused/failed/partial with bytes saved. READY keeps it: the
    // sole total. A row with nothing saved yet keeps it too — the total is
    // the only number it has.
    val showMetaSize = when (item.state) {
        DeviceDownloadState.DOWNLOADING -> false
        DeviceDownloadState.QUEUED,
        DeviceDownloadState.PAUSED,
        DeviceDownloadState.FAILED,
        DeviceDownloadState.PARTIAL -> item.bytesDownloaded <= 0L
        DeviceDownloadState.READY -> true
    }
    // Spacious pass (7 Dec 2026): the row is a Box so the × can dock to
    // the card's top-right corner (4dp inset, 48dp target) instead of the
    // action row, which then holds only the primary pill. The pause rides
    // the right end of the progress-bar row while the file is moving.
    // Layout only — no logic change: pause/resume/cancel/play stay one
    // tap away, and the swipe shortcuts are untouched.
    Box(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RaddTokens.Shape.Card)
            .background(MaterialTheme.colorScheme.surface)
            // A finished download is a file on this device: the whole row opens it
            // in the local player, with no server and no redirector involved. The
            // inner buttons still consume their own taps.
            .clickable(
                interactionSource = cardSource,
                enabled = item.playing,
                onClickLabel = if (item.playing) "Play $cleanTitle offline" else null,
                onClick = onPlay,
            )
            .pressScale(cardSource, enabled = item.playing),
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(RaddTokens.Space.Md),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(RaddTokens.Space.Sm),
        ) {
            DownloadThumb(posterUrl = item.posterUrl)
            Column(
                modifier = Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(RaddTokens.Space.Micro),
            ) {
                Text(
                    text = cleanTitle,
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.SemiBold,
                    color = MaterialTheme.colorScheme.onSurface,
                    maxLines = 2,
                )
                DownloadMetaLine(
                    // D3 (29 Nov 2026): the label compares against the PAINTED
                    // title — cleanTitle may have replaced a label-only title
                    // with "Untitled download", and then the label is new
                    // information, not a duplicate.
                    printLabel = item.shownPrintLabel(cleanTitle),
                    printLabelDescription = item.printLabelDescription(cleanTitle),
                    // Dev-cleanup (Nov 2026): an unknown total paints no size
                    // segment at all — the old lowercase "unknown size" read as
                    // a broken value, and the progress bar already says the
                    // download is moving.
                    sizeText = if (showMetaSize && item.bytesTotal > 0) formatMiB(item.bytesTotal) else null,
                )
                // Round 6: a state change animates — the status content fades
                // + scales in on the expressive effects spec while the old one
                // fades + scales out, so downloading → completed/failed/paused
                // reads as a change, not a swap. The progress bar collapses
                // with the old content. On first composition AnimatedContent
                // shows the initial content directly, so Paparazzi goldens
                // show the settled state.
                AnimatedContent(
                    targetState = item.state,
                    transitionSpec = {
                        // Paparazzi renders with a frozen clock — an animated
                        // swap would be captured mid-flight (both contents
                        // visible, overlapping), so in inspection mode the
                        // change is instant and the golden shows the settled
                        // state, the same rule as the entrance stagger.
                        if (inInspectionMode) {
                            EnterTransition.None togetherWith ExitTransition.None
                        } else {
                            // Frame-audit D3 (29 Nov 2026): the old content
                            // exits FAST (100ms) while the new one fades in on
                            // the effects spec — the crossfade used to stack
                            // both states ("Paused" over a dimmer progress
                            // fragment) for the full transition, and a frame
                            // grabbed mid-swap read as overlapping text. The
                            // overlap window is now a blink, not a state.
                            (fadeIn(animationSpec = RaddMotion.defaultEffects()) +
                                scaleIn(
                                    initialScale = 0.92f,
                                    animationSpec = RaddMotion.defaultEffects(),
                                )) togetherWith
                                (fadeOut(animationSpec = tween(100)) +
                                    scaleOut(
                                        targetScale = 0.92f,
                                        animationSpec = tween(100),
                                    ))
                        }
                    },
                    label = "deviceDownloadStateChange",
                ) { rowState ->
                // AnimatedContent lays its content out in a Box — a `when`
                // that emits several children (bar + status + attempt + saved
                // + reason) would stack them all on top of each other. The
                // inner Column restores the vertical layout the `when` had
                // when it was a direct child of the outer Column (same 2.dp
                // spacing), so the row renders exactly as before.
                Column(verticalArrangement = Arrangement.spacedBy(RaddTokens.Space.Micro)) {
                when (rowState) {
                    DeviceDownloadState.DOWNLOADING -> {
                        // Restyle 2026-11-13: rounded ends + a visible track — the bar
                        // reads as a progress bar, not a hairline. Jade now, so the
                        // bar reads as progress, not a grey hairline.
                        // An unknown size is an indeterminate bar, not a flat 0%: the
                        // bytes are moving, the total is what is unknown — and the
                        // completion gate still refuses to mark it READY.
                        // D17: the bar is 6dp, not the 4dp hairline — it reads at
                        // render scale.
                        // Spacious pass (7 Dec 2026): the pause docks to the
                        // right end of the bar row instead of the action row
                        // (canPause is definitionally true here — only a row
                        // actually moving can be paused).
                        if (item.canPause) {
                            ProgressBarWithPause(
                                progress = if (item.bytesTotal > 0) ({ shownProgress }) else null,
                                onPause = onPause,
                                pauseSource = pauseSource,
                                pauseDescription = "Pause $cleanTitle",
                            )
                        } else if (item.bytesTotal > 0) {
                            LinearProgressIndicator(
                                progress = { shownProgress },
                                modifier = Modifier.fillMaxWidth().height(6.dp),
                                color = MaterialTheme.colorScheme.primary,
                                trackColor = MaterialTheme.colorScheme.surfaceVariant,
                                strokeCap = StrokeCap.Round,
                            )
                        } else {
                            LinearProgressIndicator(
                                modifier = Modifier.fillMaxWidth().height(6.dp),
                                color = MaterialTheme.colorScheme.primary,
                                trackColor = MaterialTheme.colorScheme.surfaceVariant,
                                strokeCap = StrokeCap.Round,
                            )
                        }
                        Text(
                            deviceProgressBytesLine(item),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        // Smart downloader (8 Dec 2026): the row names the
                        // bytes it reused from what was watched.
                        reusedLine(item.reusedBytes)?.let { reused ->
                            Text(
                                reused,
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        // Screenshot pass 2 (30 Nov 2026): the speed rides its
                        // own line — the one-string form wrapped mid-unit
                        // ("174 KB/ s"). The speed token never splits now.
                        deviceProgressSpeedLine(item)?.let { speed ->
                            Text(
                                speed,
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                    DeviceDownloadState.QUEUED -> {
                        // Phase 4 (Downloads #7): a queued download is waiting,
                        // not downloading at 0% — no determinate bar, and the
                        // line names its place in line when it is not next.
                        // Data Saver mode (Dec 2026): a deferred row waits
                        // for Wi-Fi, not for its turn — it says so.
                        Text(
                            if (isDeferred) {
                                "Waiting for Wi-Fi"
                            } else if (queuePosition != null && queuePosition > 1) {
                                "Queued · #$queuePosition in queue"
                            } else {
                                "Queued"
                            },
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurface,
                        )
                        bytesSavedLine(item.bytesDownloaded, item.bytesTotal, item.percent)?.let { saved ->
                            Text(
                                saved,
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                    DeviceDownloadState.PAUSED, DeviceDownloadState.FAILED, DeviceDownloadState.PARTIAL -> {
                        // Phase 4 (Downloads #2): a stalled row keeps its
                        // progress — a dimmed bar at the saved share, so the
                        // viewer can see how far it got instead of losing the
                        // bar the moment it stops moving.
                        if (item.bytesTotal > 0) {
                            LinearProgressIndicator(
                                progress = { shownProgress },
                                modifier = Modifier.fillMaxWidth().height(6.dp),
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                trackColor = MaterialTheme.colorScheme.surfaceVariant,
                                strokeCap = StrokeCap.Round,
                            )
                        }
                        Text(
                            deviceStatusLine(item),
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurface,
                        )
                        // Spacious pass (7 Dec 2026): the attempt folds into
                        // the saved line — one bodySmall line ("Attempt 2 ·
                        // 300 MB of 1.3 GB · 23%") instead of two stacked
                        // lines. The reason stays its own line when present.
                        attemptAndSavedLine(
                            attempt = deviceAttemptLine(item.attempts),
                            saved = bytesSavedLine(item.bytesDownloaded, item.bytesTotal, item.percent),
                        )?.let { folded ->
                            Text(
                                folded,
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        // The stored reason, under the generic line: a dead source, a
                        // wrong content type and a full disk must not all read the same.
                        item.failureReason?.let { reason ->
                            Text(
                                reason,
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                    DeviceDownloadState.READY -> {
                        // D15: a finished row says so — a jade check that draws
                        // in with the S7 spring, plus "Downloaded ✓" in words.
                        // Distinct from paused/failed at a glance.
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(RaddTokens.Space.Sm),
                        ) {
                            DoneCheck()
                            Text(
                                deviceStatusLine(item),
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurface,
                            )
                        }
                        // Smart downloader (8 Dec 2026): the finished row
                        // still names what it reused from watched bytes.
                        reusedLine(item.reusedBytes)?.let { reused ->
                            Text(
                                reused,
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                }
                }
                }
            }
            // Spacious pass (7 Dec 2026): the pill sits BELOW the corner ×
            // band — the × occupies 4..52dp from the card top, so the pill
            // starts at 56dp (4dp inset + 48dp × + 4dp gap). The 44dp top
            // padding is that 56dp minus the 12dp card padding; on a
            // taller row the centred column only pushes it further down,
            // never up. A moving or queued row has no pill — the bare 48dp
            // spacer keeps the corner × clear of the title above, without
            // growing the row the way the padded column would.
            // Data Saver mode (Dec 2026): a deferred row DOES have a pill —
            // "Download now", the tap-to-override that starts it on mobile
            // data. A plain queued row still has none.
            val showDownloadNow = isDeferred && item.state == DeviceDownloadState.QUEUED
            if (item.playing || item.canResume || showDownloadNow) {
                Row(
                    modifier = Modifier.padding(top = 44.dp),
                    horizontalArrangement = Arrangement.spacedBy(RaddTokens.Space.Xs),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    // Audit 3-15 (Dec 2026): one affordance for the row's primary
                    // action — the outlined pill the keep rows already use for
                    // Resume/Retry. The finished row's dark play circle and the
                    // paused row's bare play icon were different shapes for the
                    // same job (play / resume / retry), and the circle read as a
                    // dark blob against the row. Pause stays an icon: it is a
                    // secondary action while the file is moving, same as the
                    // keep rows.
                    // Spacious pass (7 Dec 2026): the pause now docks to the
                    // progress-bar row and the × to the card's top-right corner,
                    // so this row holds only the primary pill.
                    if (item.playing) {
                        OutlinedButton(
                            onClick = onPlay,
                            interactionSource = playSource,
                            modifier = Modifier
                                .heightIn(min = 48.dp)
                                .pressScale(playSource)
                                .semantics { contentDescription = "Play $cleanTitle" },
                        ) { Text("Play") }
                    }
                    if (item.canResume) {
                        // A failed row retries; a paused or partial row resumes —
                        // the keep rows' convention, so the label says what the
                        // tap does.
                        val resumeLabel = if (item.state == DeviceDownloadState.FAILED) "Retry" else "Resume"
                        OutlinedButton(
                            onClick = onResume,
                            interactionSource = resumeSource,
                            modifier = Modifier
                                .heightIn(min = 48.dp)
                                .pressScale(resumeSource)
                                .semantics { contentDescription = "$resumeLabel $cleanTitle" },
                        ) { Text(resumeLabel) }
                    }
                    if (showDownloadNow) {
                        // Data Saver mode (Dec 2026): tap-to-override — the
                        // viewer chose to spend mobile data on this one now.
                        OutlinedButton(
                            onClick = onDownloadNow,
                            interactionSource = downloadNowSource,
                            modifier = Modifier
                                .heightIn(min = 48.dp)
                                .pressScale(downloadNowSource)
                                .semantics { contentDescription = "Download $cleanTitle now" },
                        ) { Text("Download now") }
                    }
                }
            } else {
                Spacer(Modifier.size(48.dp))
            }
            PressHaptics(playSource)
            PressHaptics(pauseSource)
            PressHaptics(resumeSource)
            PressHaptics(downloadNowSource)
            PressHaptics(cardSource)
            PressHaptics(removeSource)
        }
    // Spacious pass (7 Dec 2026): delete/cancel × docked to the card's
    // top-right corner — 4dp inset, 48dp target, same action and label.
    IconButton(
        onClick = onRemove,
        interactionSource = removeSource,
        modifier = Modifier
            .align(Alignment.TopEnd)
            .padding(4.dp)
            .pressScale(removeSource)
            .semantics {
                contentDescription = "${if (item.playing) "Delete" else "Cancel"} $cleanTitle"
            },
    ) {
        Icon(
            painter = painterResource(R.drawable.ic_action_close),
            contentDescription = null,
        )
    }
    }
}

/** One honest sentence per DownloadManager state. Internal so the run-9 label test can pin the pause cause. */
internal fun deviceStatusLine(item: DeviceDownload): String {
    val percent = item.percent?.let { " $it%" } ?: ""
    return when (item.state) {
        // Phase 4 (Downloads #7): a queued row says it is waiting — never
        // "Queued 0%", which reads as downloading at 0%.
        DeviceDownloadState.QUEUED -> "Queued"
        DeviceDownloadState.DOWNLOADING -> "Downloading$percent"
        // Screenshot pass 2 (30 Nov 2026): a paused row names its cause —
        // pass 2 caught one paused at 1% with no reason at all. A tap
        // reads as a tap; a job that died on its own says so, so the
        // viewer knows Resume is the fix, not a mystery. An old row
        // (pauseKind null) keeps the generic line — an unknown cause is
        // never invented.
        // Spacious pass (7 Dec 2026): the generic line is just "Paused" —
        // the Resume pill beside it already says what to do. The cause
        // stays only for STOPPED.
        DeviceDownloadState.PAUSED -> when (item.pauseKind) {
            DeviceDownloadPauseKind.STOPPED -> "Paused — stopped on its own"
            else -> "Paused"
        }
        // D15: a finished row says so in words, with the jade check beside it.
        // P1-13: "saved on this device" — the old "plays here or in any
        // video player" is the same engineer-facing copy the empty state
        // dropped; the file plays offline in RaddStream.
        // P2 (Nov 2026): the full sentence wrapped to three lines in the
        // narrow text column ("Downloaded ✓ — / saved on this / device").
        // One short line now — the file's saved state is already carried
        // by the bytes line below ("1.3 GB saved") and the empty state.
        // Frame-audit D5 (29 Nov 2026): the check lives in the DoneCheck
        // icon beside this text — "Downloaded ✓" in words is a SECOND
        // checkmark. One check only: the icon draws it, the words say it.
        DeviceDownloadState.READY -> "Downloaded"
        DeviceDownloadState.FAILED -> "Download failed — resume, or cancel and try again"
        // P1-13: no percent here — the saved-bytes line below already
        // carries it ("450 MB of 1.0 GB saved · 45%"), and the same
        // wording without a percent is what the notification already
        // paints (DownloadService PARTIAL).
        DeviceDownloadState.PARTIAL -> "Partially saved — retry to finish the missing parts"
    }
}

/**
 * Phase 4 (Downloads #2): the bytes a stalled row has already saved —
 * "300 MB of 1.3 GB · 23%" — so a paused or failed row keeps its
 * progress in words as well as in the dimmed bar. Null while nothing has
 * arrived yet. Audit Q1 (1 Dec 2026): the "saved" word made the line long
 * enough to wrap in the narrow row column — the short form fits one line,
 * and the percent (the part that matters) stays visible.
 */
internal fun bytesSavedLine(bytesDownloaded: Long, bytesTotal: Long, percent: Int?): String? {
    if (bytesDownloaded <= 0L) return null
    val bytes = if (bytesTotal > 0) {
        "${formatMiB(bytesDownloaded)} of ${formatMiB(bytesTotal)}"
    } else {
        formatMiB(bytesDownloaded)
    }
    return if (percent != null) "$bytes · $percent%" else bytes
}

/**
 * Smart downloader (8 Dec 2026): the row names the bytes it reused from
 * what the viewer already watched — "Reused 400 MB from what you watched".
 * Null when nothing was reused (every old row, and every download that
 * started from zero).
 */
internal fun reusedLine(reusedBytes: Long): String? =
    if (reusedBytes > 0L) "Reused ${formatMiB(reusedBytes)} from what you watched" else null

/**
 * The downloading lines: real percent + real bytes on one line, real speed
 * + ETA on the next, from the same rolling rate the service reports —
 * "calculating" until the second tick, never a guessed number. Phase 4
 * (Downloads #1): mirrors [keepProgressLine] exactly — the device row was
 * the only one missing its bytes. "Starting…" while nothing has arrived and
 * the total is unknown; bytes + "size unknown" when the total is unknown
 * (9 Dec 2026, G6 — the bytes are moving, the total is what is unknown),
 * never "X / unknown size" as a fraction.
 *
 * Screenshot pass 2 (30 Nov 2026): this used to be ONE string ("2% · 66 MB
 * / 2.3 GB · 174 KB/s · 3 hr left") in one Text, and the narrow column
 * broke it mid-token — "174 KB/ s". A speed is one unbreakable token, so
 * the line is two lines now: the bytes line can wrap at its "·" joins and
 * the speed line is short enough never to wrap at all.
 */
internal fun deviceProgressBytesLine(item: DeviceDownload): String {
    if (item.bytesDownloaded <= 0L && item.bytesTotal <= 0L) return "Starting…"
    val percent = item.percent?.let { "$it% · " } ?: ""
    return if (item.bytesTotal > 0) {
        "$percent${formatMiB(item.bytesDownloaded)} / ${formatMiB(item.bytesTotal)}"
    } else {
        // 9 Dec 2026 (unknown-size completion, G6): the bytes are moving
        // but no total was ever reported — say so in words, so the row
        // never reads as a download stuck at a share it cannot show.
        // The bar above this line is already indeterminate for this row.
        "$percent${formatMiB(item.bytesDownloaded)} · size unknown"
    }
}

/** The speed half of the downloading line, or null while starting (the bytes line already says "Starting…"). */
internal fun deviceProgressSpeedLine(item: DeviceDownload): String? {
    if (item.bytesDownloaded <= 0L && item.bytesTotal <= 0L) return null
    // D11: a download at 0 B/s for longer than the stall window says so —
    // "calculating…" is only the first seconds, never minutes of no movement.
    return if (item.stalled) {
        "Stalled — check connection"
    } else if (item.bytesPerSec > 0) {
        DownloadSpeed.formatSpeed(item.bytesPerSec) +
            // Round 6: drop the "about " from the ETA — "12.0 MB/s · 1 min
            // left" fits the meta line in 2 lines at 1.0x, while "about 1
            // min left" wrapped to a third line with "left" orphaned.
            // formatEta itself keeps "about " (its test pins it, and the
            // notification uses it) — only the row line trims it.
            (DownloadSpeed.formatEta(item.etaSeconds)?.let { " · ${it.removePrefix("about ")}" } ?: "")
    } else {
        "calculating…"
    }
}

// Robo run 9: the print label is painted only when it says something the
// title does not — and it speaks with the title, so two keeps sharing one
// rank label ("Rank #1") never speak identically. Internal for the run-9
// label test.
//
// Stitch Downloads mockup (2026-11-15): same row as a device download —
// thumb + title + "quality · size" + jade progress, icon actions on the
// right (play when finished, × to remove). A failed keep keeps its text
// "Retry" button: the mockup has no failed row, and the label test pins
// the word. The status pill is gone, same as the device row.
@Composable
internal fun KeptItemRow(
    item: KeptItem,
    onPlay: () -> Unit,
    onCancel: () -> Unit,
    onRetry: () -> Unit,
    onPause: () -> Unit = {},
    // Phase 4 (Downloads #4): a VIP-gated keep offers the upgrade, not Retry.
    onUpgrade: () -> Unit = {},
) {
    // Frame-audit D3 (29 Nov 2026): a stored title that is only the
    // quality label ("Standard quality") is not a title — the row shows
    // "Untitled download" instead of wearing the quality as a name.
    val cleanTitle = displayDownloadTitle(cleanDownloadTitle(item.title), item.printLabel)
    // D8 + D16: same glide as the device row — the bar animates to the live
    // share on the expressive spatial spring (round 6: was the 250ms tween);
    // reduced motion snaps to the live value.
    val reduceMotion = rememberReduceMotion()
    val inInspectionMode = LocalInspectionMode.current
    val animatedProgress by animateFloatAsState(
        targetValue = item.progress,
        animationSpec = RaddMotion.defaultSpatial(),
        label = "keepProgress",
    )
    val shownProgress = if (reduceMotion) item.progress else animatedProgress
    // D16: one press source per action — the scale tracks the real press
    // and the haptic ticks once on press-down.
    val playSource = remember { MutableInteractionSource() }
    val pauseSource = remember { MutableInteractionSource() }
    val retrySource = remember { MutableInteractionSource() }
    val cancelSource = remember { MutableInteractionSource() }
    val upgradeSource = remember { MutableInteractionSource() }
    // Spacious pass (7 Dec 2026): the meta line drops the total whenever a
    // bytes/saved line already carries it — downloading / no-space (the
    // bytes line), queued/paused/failed/expiring/expired with bytes saved.
    // READY and GATED keep it: the sole total there by the plan's rule.
    val showMetaSize = when (item.state) {
        KeepState.DOWNLOADING, KeepState.NO_SPACE -> false
        KeepState.QUEUED,
        KeepState.PAUSED,
        KeepState.FAILED,
        KeepState.EXPIRING,
        KeepState.EXPIRED -> item.bytesDownloaded <= 0L
        KeepState.GATED, KeepState.READY -> true
    }
    // Spacious pass (7 Dec 2026): same Box as the device row — the ×
    // docks to the card's top-right corner (4dp inset, 48dp target) and
    // the action column holds only the primary pill. The pause rides the
    // right end of the progress-bar row while the keep is moving.
    // Layout only — no logic change.
    Box(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RaddTokens.Shape.Card)
            .background(MaterialTheme.colorScheme.surface),
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(RaddTokens.Space.Md),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(RaddTokens.Space.Sm),
        ) {
            DownloadThumb(posterUrl = item.posterUrl)
            Column(
                modifier = Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(RaddTokens.Space.Micro),
            ) {
                Text(cleanTitle, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold, color = MaterialTheme.colorScheme.onSurface, maxLines = 2)
                DownloadMetaLine(
                    // D3 (29 Nov 2026): the label compares against the PAINTED
                    // title — cleanTitle may have replaced a label-only title
                    // with "Untitled download", and then the label is new
                    // information, not a duplicate.
                    printLabel = item.shownPrintLabel(cleanTitle),
                    printLabelDescription = item.printLabelDescription(cleanTitle),
                    sizeText = if (showMetaSize && item.bytesTotal > 0) formatMiB(item.bytesTotal) else null,
                )
                // Round 6: a state change animates — same fade + scale on the
                // expressive effects spec as the device row, so downloading →
                // completed/failed/paused reads as a change, not a swap. The
                // progress bar collapses with the old content. On first
                // composition AnimatedContent shows the initial content
                // directly, so Paparazzi goldens show the settled state.
                AnimatedContent(
                    targetState = item.state,
                    transitionSpec = {
                        // Paparazzi renders with a frozen clock — an animated
                        // swap would be captured mid-flight (both contents
                        // visible, overlapping), so in inspection mode the
                        // change is instant and the golden shows the settled
                        // state, the same rule as the entrance stagger.
                        if (inInspectionMode) {
                            EnterTransition.None togetherWith ExitTransition.None
                        } else {
                            // Frame-audit D3 (29 Nov 2026): the old content
                            // exits FAST (100ms) while the new one fades in on
                            // the effects spec — the crossfade used to stack
                            // both states ("Paused" over a dimmer progress
                            // fragment) for the full transition, and a frame
                            // grabbed mid-swap read as overlapping text. The
                            // overlap window is now a blink, not a state.
                            (fadeIn(animationSpec = RaddMotion.defaultEffects()) +
                                scaleIn(
                                    initialScale = 0.92f,
                                    animationSpec = RaddMotion.defaultEffects(),
                                )) togetherWith
                                (fadeOut(animationSpec = tween(100)) +
                                    scaleOut(
                                        targetScale = 0.92f,
                                        animationSpec = tween(100),
                                    ))
                        }
                    },
                    label = "keepStateChange",
                ) { rowState ->
                // AnimatedContent lays its content out in a Box — a `when`
                // that emits several children would stack them all on top of
                // each other. The inner Column restores the vertical layout
                // the `when` had as a direct child of the outer Column (same
                // 2.dp spacing), so the row renders exactly as before.
                Column(verticalArrangement = Arrangement.spacedBy(RaddTokens.Space.Micro)) {
                when (rowState) {
                    KeepState.DOWNLOADING, KeepState.NO_SPACE -> {
                        // Restyle 2026-11-13: rounded ends + a visible track, same as
                        // the active-download bar above — one progress language. Jade now.
                        // D17: the bar is 6dp, not the 4dp hairline.
                        // Spacious pass (7 Dec 2026): while the keep is moving,
                        // the pause docks to the right end of the bar row. A
                        // stalled NO_SPACE row keeps the bar alone — it has no
                        // pause, only Retry.
                        if (item.state == KeepState.DOWNLOADING) {
                            ProgressBarWithPause(
                                progress = { shownProgress },
                                onPause = onPause,
                                pauseSource = pauseSource,
                                pauseDescription = "Pause $cleanTitle",
                            )
                        } else {
                            LinearProgressIndicator(
                                progress = { shownProgress },
                                modifier = Modifier.fillMaxWidth().height(6.dp),
                                color = MaterialTheme.colorScheme.primary,
                                trackColor = MaterialTheme.colorScheme.surfaceVariant,
                                strokeCap = StrokeCap.Round,
                            )
                        }
                        Text(
                            keepProgressBytesLine(item),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        // Screenshot pass 2 (30 Nov 2026): the speed rides its
                        // own line — the one-string form wrapped mid-unit
                        // ("174 KB/ s"). The speed token never splits now.
                        keepProgressSpeedLine(item, includeSpeed = item.state == KeepState.DOWNLOADING)?.let { speed ->
                            Text(
                                speed,
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        // The bar is the progress, the line is the reason: a stalled
                        // NO_SPACE row must say why, not just show a frozen bar and
                        // a button.
                        if (item.state == KeepState.NO_SPACE) {
                            Text(statusLine(item), style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurface)
                        }
                    }
                    KeepState.QUEUED -> {
                        // Phase 4 (Downloads #7): waiting, not downloading at
                        // 0% — no determinate bar, just the reason it waits.
                        Text(statusLine(item), style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurface)
                        bytesSavedLine(item.bytesDownloaded, item.bytesTotal, item.percent)?.let { saved ->
                            Text(
                                saved,
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                    KeepState.GATED -> {
                        // Phase 4 (Downloads #4): gated, not downloading — no
                        // bar, just the reason, same shape as the QUEUED branch.
                        // (Fix 2026-11-24: this branch was missing and the
                        // 'when' failed to compile — GATED is the 8th state.)
                        // Spacious pass (7 Dec 2026): the full-width "View VIP
                        // options" pill is gone from below the text — it rides
                        // the action column as the short "VIP options" pill,
                        // and the × rides the card's top-right corner. The
                        // status sentence keeps the whole text column.
                        Text(statusLine(item), style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurface)
                        bytesSavedLine(item.bytesDownloaded, item.bytesTotal, item.percent)?.let { saved ->
                            Text(
                                saved,
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                    KeepState.PAUSED, KeepState.FAILED -> {
                        // Phase 4 (Downloads #2): a stalled row keeps its
                        // progress — a dimmed bar at the saved share.
                        if (item.bytesTotal > 0) {
                            LinearProgressIndicator(
                                progress = { shownProgress },
                                modifier = Modifier.fillMaxWidth().height(6.dp),
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                trackColor = MaterialTheme.colorScheme.surfaceVariant,
                                strokeCap = StrokeCap.Round,
                            )
                        }
                        Text(statusLine(item), style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurface)
                        // Spacious pass (7 Dec 2026): the attempt folds into
                        // the saved line — one bodySmall line ("Attempt 3 of 6
                        // · 100 MB of 1.0 GB · 10%") instead of two stacked
                        // lines. The reason stays its own line when present.
                        attemptAndSavedLine(
                            attempt = keepAttemptLine(item.attempt),
                            saved = bytesSavedLine(item.bytesDownloaded, item.bytesTotal, item.percent),
                        )?.let { folded ->
                            Text(
                                folded,
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        // The stored reason, under the generic line — same rule as
                        // the device row.
                        item.failureReason?.let { reason ->
                            Text(
                                reason,
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                    KeepState.READY, KeepState.EXPIRING -> {
                        // D15: a finished keep says so — the jade check draws in
                        // with the S7 spring, plus "Downloaded" in words.
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(RaddTokens.Space.Sm),
                        ) {
                            DoneCheck()
                            Text(statusLine(item), style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurface)
                        }
                        // The stored reason, under the generic line — same rule as
                        // the device row.
                        item.failureReason?.let { reason ->
                            Text(
                                reason,
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                    KeepState.EXPIRED -> {
                        // Frame-audit D4 (29 Nov 2026): the TTL-aged keep stays
                        // visible — no DoneCheck (it is not a good download any
                        // more), no progress bar (nothing is moving), just the
                        // status line and the bytes still on the device, so the
                        // list and the storage meter agree again.
                        Text(statusLine(item), style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurface)
                        bytesSavedLine(item.bytesDownloaded, item.bytesTotal, item.percent)?.let { saved ->
                            Text(
                                saved,
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                }
                }
                }
            }
            // Spacious pass (7 Dec 2026): the pill sits BELOW the corner ×
            // band — the × occupies 4..52dp from the card top, so the pill
            // starts at 56dp (4dp inset + 48dp × + 4dp gap). The 44dp top
            // padding is that 56dp minus the 12dp card padding; on a
            // taller row the centred column only pushes it further down,
            // never up. A moving, queued or unplayable finished row has no
            // pill — the bare 48dp spacer keeps the corner × clear of the
            // title above, without growing the row the way the padded
            // column would.
            val hasPrimaryPill = item.playable ||
                item.state == KeepState.FAILED ||
                item.state == KeepState.NO_SPACE ||
                item.state == KeepState.GATED ||
                item.state == KeepState.PAUSED
            if (hasPrimaryPill) {
                Row(
                    modifier = Modifier.padding(top = 44.dp),
                    horizontalArrangement = Arrangement.spacedBy(RaddTokens.Space.Xs),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    // Audit 3-15 (Dec 2026): the playable keep's primary action is
                    // the same outlined pill as Resume/Retry below — not the dark
                    // play circle the device rows used to wear.
                    // Spacious pass (7 Dec 2026): the pause now docks to the
                    // progress-bar row and the × to the card's top-right corner,
                    // so this column holds only the primary pill.
                    if (item.playable) {
                        OutlinedButton(
                            onClick = onPlay,
                            interactionSource = playSource,
                            modifier = Modifier
                                .heightIn(min = 48.dp)
                                .pressScale(playSource)
                                .semantics { contentDescription = "Play $cleanTitle" },
                        ) { Text("Play") }
                    }
                    when (item.state) {
                        KeepState.FAILED, KeepState.NO_SPACE -> {
                            // Phase 4 (Downloads #3): a dead keep can be removed,
                            // not only retried forever.
                            OutlinedButton(
                                onClick = onRetry,
                                interactionSource = retrySource,
                                modifier = Modifier
                                    .heightIn(min = 48.dp)
                                    .pressScale(retrySource)
                                    .semantics { contentDescription = "Retry $cleanTitle" },
                            ) { Text("Retry") }
                        }
                        KeepState.GATED -> {
                            // Phase 4 (Downloads #4): Retry cannot succeed — the
                            // gate will refuse again. The short "VIP options" pill
                            // rides here in the action column now, not full-width
                            // below the status text.
                            OutlinedButton(
                                onClick = onUpgrade,
                                interactionSource = upgradeSource,
                                modifier = Modifier
                                    .heightIn(min = 48.dp)
                                    .pressScale(upgradeSource)
                                    .semantics { contentDescription = "View VIP options $cleanTitle" },
                            ) { Text("VIP options") }
                        }
                        KeepState.PAUSED -> {
                            OutlinedButton(
                                onClick = onRetry,
                                interactionSource = retrySource,
                                modifier = Modifier
                                    .heightIn(min = 48.dp)
                                    .pressScale(retrySource)
                                    .semantics { contentDescription = "Resume $cleanTitle" },
                            ) { Text("Resume") }
                        }
                        // DOWNLOADING (pause rides the bar row), QUEUED (D19: a
                        // queued keep is not downloading yet — a Pause button on
                        // it is a contradiction) and finished rows carry no pill
                        // here; only the corner ×.
                        KeepState.DOWNLOADING, KeepState.QUEUED, KeepState.READY, KeepState.EXPIRING, KeepState.EXPIRED -> {}
                    }
                }
            } else {
                Spacer(Modifier.size(48.dp))
            }
            PressHaptics(playSource)
            PressHaptics(pauseSource)
            PressHaptics(retrySource)
            PressHaptics(cancelSource)
            PressHaptics(upgradeSource)
        }
    // Spacious pass (7 Dec 2026): delete/cancel/dismiss × docked to the
    // card's top-right corner — 4dp inset, 48dp target, same action. The
    // label per state is the one the old in-row × wore: "Cancel" on a
    // failed / no-space row (the Retry pill beside it is the retry),
    // "Dismiss" on a gated row, "Delete" once finished on device.
    IconButton(
        onClick = onCancel,
        interactionSource = cancelSource,
        modifier = Modifier
            .align(Alignment.TopEnd)
            .padding(4.dp)
            .pressScale(cancelSource)
            .semantics {
                contentDescription = "${
                    if (item.state == KeepState.FAILED || item.state == KeepState.NO_SPACE) "Cancel"
                    else keepActionLabel(item.state) ?: "Cancel"
                } $cleanTitle"
            },
    ) {
        Icon(
            painter = painterResource(R.drawable.ic_action_close),
            contentDescription = null,
        )
    }
    }
}

/**
 * The destructive/cancellation action label for a kept item:
 * "Cancel" while in-flight or waiting, "Delete" once completed on device,
 * "Dismiss" for a VIP-gated row (Phase 4, Downloads #4 — its × dismisses
 * the row; there is no Retry to label any more).
 */
internal fun keepActionLabel(state: KeepState): String? = when (state) {
    KeepState.READY, KeepState.EXPIRING, KeepState.EXPIRED -> "Delete"
    KeepState.DOWNLOADING, KeepState.QUEUED, KeepState.PAUSED -> "Cancel"
    KeepState.FAILED, KeepState.NO_SPACE -> "Retry"
    KeepState.GATED -> "Dismiss"
}

/** One honest sentence per state. No provenance, no invented progress. */
private fun statusLine(item: KeptItem): String {
    val percent = item.percent?.let { " $it%" } ?: ""
    return when (item.state) {
        // P1-13: no percent here — the saved-bytes line below already
        // carries it when anything has arrived, so the state stays one
        // short sentence in words.
        KeepState.QUEUED -> "Queued for download"
        KeepState.DOWNLOADING -> "Downloading$percent"
        KeepState.PAUSED -> "Paused"
        KeepState.NO_SPACE -> "Not enough space to finish — free room and retry"
        KeepState.GATED -> "Locked to VIP — this quality needs a VIP plan"
        // D15: a finished keep says so in words, with the jade check beside it.
        // P2 (Nov 2026): same three-line wrap as the device row in this
        // narrow column — one short line now; "available offline" is
        // already what the whole Downloads screen means.
        // Frame-audit D5 (29 Nov 2026): the check lives in the DoneCheck
        // icon beside this text — "Downloaded ✓" in words is a SECOND
        // checkmark. One check only: the icon draws it, the words say it.
        KeepState.READY -> "Downloaded"
        KeepState.EXPIRING -> "Kept — expires in ${formatRemaining(item.remainingMillis(System.currentTimeMillis()))}"
        KeepState.FAILED -> "Download failed — retry to resume"
        // Frame-audit D4 (29 Nov 2026): the TTL-aged keep, still on the
        // device, pending deletion — visible, not playable, Delete only.
        KeepState.EXPIRED -> "Expired — will be removed"
    }
}

/**
 * The keep downloading lines: real percent + real bytes on one line, real
 * speed + ETA on the next, from the same rolling rate the device row
 * reports — "calculating" until the second tick, never a guessed number.
 * Dev-cleanup (Nov 2026): while nothing has arrived and the total is unknown there are no
 * byte counts to show — the old "0 KB / unknown size · calculating…" read as a broken
 * counter. The line is just "Starting…" until the first bytes land.
 * P1-13: speed/ETA ride only while the row is actively downloading — a
 * NO_SPACE row is stalled, not moving, so it shows percent + bytes only
 * (no "calculating…" for a download that cannot move).
 * Screenshot pass 2 (30 Nov 2026): two lines, not one string — the
 * one-string form wrapped mid-unit ("174 KB/ s") in the narrow column.
 */
internal fun keepProgressBytesLine(item: KeptItem): String {
    if (item.bytesDownloaded <= 0L && item.bytesTotal <= 0L) return "Starting…"
    val percent = item.percent?.let { "$it% · " } ?: ""
    // The total is unknown: the bytes-so-far stand alone, never "X / unknown
    // size" — the lowercase "unknown size" read as a broken value (B3).
    return if (item.bytesTotal > 0) {
        "$percent${formatMiB(item.bytesDownloaded)} / ${formatMiB(item.bytesTotal)}"
    } else {
        "$percent${formatMiB(item.bytesDownloaded)}"
    }
}

/**
 * The speed half of the keep downloading line, or null while starting or
 * when the row is not actively downloading (a NO_SPACE row shows percent +
 * bytes only — no "calculating…" for a download that cannot move).
 * Screenshot pass 2 (30 Nov 2026): same split as the device row — one long
 * string broke mid-unit ("174 KB/ s") in the narrow column.
 */
internal fun keepProgressSpeedLine(item: KeptItem, includeSpeed: Boolean = true): String? {
    if (!includeSpeed) return null
    if (item.bytesDownloaded <= 0L && item.bytesTotal <= 0L) return null
    // D11: same stall rule as the device row — 0 B/s past the stall window
    // says so; "calculating…" is only the first seconds.
    return if (item.stalled) {
        "Stalled — check connection"
    } else if (item.bytesPerSec > 0) {
        DownloadSpeed.formatSpeed(item.bytesPerSec) +
            // Round 6: same "about " trim as the device row — the ETA
            // reads "1 min left" and the meta line fits in 2 lines.
            (DownloadSpeed.formatEta(item.etaSeconds)?.let { " · ${it.removePrefix("about ")}" } ?: "")
    } else {
        "calculating…"
    }
}

/** "2 h 14 m", "42 min", "less than a minute" — the countdown an EXPIRING row speaks. */
internal fun formatRemaining(remainingMillis: Long?): String {
    // Dev-cleanup (Nov 2026): an unknown countdown is "less than a minute",
    // never the bare word "soon" — "Kept — expires in soon" is a broken
    // sentence. Near-unreachable today (EXPIRING needs a non-null expiry),
    // but wrong if it ever fires.
    val millis = remainingMillis ?: return "less than a minute"
    if (millis <= 0L) return "less than a minute"
    val totalMinutes = millis / 60_000L
    if (totalMinutes < 1L) return "less than a minute"
    if (totalMinutes < 60L) return "$totalMinutes min"
    val hours = totalMinutes / 60L
    val minutes = totalMinutes % 60L
    return if (minutes == 0L) "$hours h" else "$hours h $minutes m"
}

/**
 * The title a download row paints: the stored title with a trailing
 * "(YYYY)" stripped — the same rule Detail paints with, as far as the
 * row's data reaches. A download row carries no year, type or languages
 * (the engine task stores the title only), so only the year strips here;
 * "Scary Movie" keeps its Movie and "The English Patient" keeps its
 * English, because the rule never strips a word it cannot prove is a
 * suffix. The full year/language/type strip needs the post plumbed to
 * the row — a data-model change, not this restyle.
 */
internal fun cleanDownloadTitle(title: String): String =
    UserWords.stripTitleSuffixes(title, year = null, contentType = null, languages = emptyList())

/**
 * The row's poster slot (D10). A keep whose catalog post is already in the
 * app's cache paints its real poster; everything else paints the same
 * initials tile the poster cards use — never a fetched poster that does
 * not exist, never a fake one. A device row paints real art when its
 * enqueue site knew the poster (the Detail screen's post, or Smart
 * Downloads' fetched detail — carried on the stored row at enqueue
 * time); an older row, or one enqueued without a poster, keeps the tile.
 */
@Composable
private fun DownloadThumb(posterUrl: String?) {
    // PosterCard pattern: a null URL paints the fallback tile directly.
    // CatalogImage resolves Hilt singletons at composition (imageSizingHolder
    // via EntryPointAccessors.fromApplication), and Paparazzi's layoutlib
    // context has no Hilt application — calling it with a null URL crashes
    // the snapshot (IllegalStateException, DownloadsPaparazziLargeFontTest).
    // The tile is identical either way: CatalogImage's own null-URL path
    // renders this same ImageFallbackCard.
    // Video audit issue 32 (Nov 2026): no monogram here — the same
    // branded placeholder PosterCard paints (mark only, never a
    // two-letter box, and never the title twice — the title already sits
    // in the text column beside the thumb, and a monogram ("IO", "IC")
    // reads as content that is not there). Same fix as SearchResultRow.
    // Spacious pass (7 Dec 2026): the thumb shrinks 56×84→48×72dp.
    val thumbModifier = Modifier
        .size(width = 48.dp, height = 72.dp)
        .clip(RaddTokens.Shape.Thumb)
    if (posterUrl == null) {
        ImageFallbackCard(
            label = null,
            modifier = thumbModifier,
        )
    } else {
        // Frame-audit H2 (29 Nov 2026): white-background logo art never
        // renders as a thumb — sampled on arrival, falls back to the dark
        // branded placeholder.
        var whiteLogoArt by remember(posterUrl) { mutableStateOf(false) }
        if (whiteLogoArt) {
            ImageFallbackCard(
                label = null,
                modifier = thumbModifier,
            )
        } else {
            CatalogImage(
                url = posterUrl,
                contentDescription = null,
                // Speed audit S-7 (Dec 2026): a 48x72 dp row thumb, not a rail tile.
                surface = ImageSurface.Thumb,
                // Video audit issue 32: no monogram on the error slot either —
                // a dead poster URL paints the branded placeholder, never the
                // title twice (the text column beside the thumb already
                // carries it).
                fallbackLabel = null,
                modifier = thumbModifier,
                onBitmap = { bitmap ->
                    whiteLogoArt = bitmap?.let(::isWhiteLogoArt) ?: false
                },
            )
        }
    }
}

/**
 * D21: split a print label into its quality badge and the rest — "1080p ·
 * High bitrate" becomes badge "1080p" + "High bitrate"; "720p" is a badge
 * alone; "Rank #1" is not a quality at all, so it stays whole (the run-9
 * label rule still paints it once). Pure, so a unit test pins it.
 */
internal fun qualityBadgeParts(printLabel: String?): Pair<String?, String?> {
    if (printLabel.isNullOrBlank()) return null to null
    val firstToken = printLabel.split('·', ' ').firstOrNull()?.trim().orEmpty()
    val isQuality = firstToken.matches(Regex("""(?i)^\d{3,4}p$|^4k$|^8k$"""))
    if (!isQuality) return null to printLabel
    val rest = printLabel.removePrefix(firstToken).trim().trimStart('·').trim()
    return firstToken to rest.ifBlank { null }
}

/**
 * Round 5 (Downloads): the meta-line remainder at large font scale.
 * "High bitrate" fits the remainder column at 1.0x (11sp) but at 1.3x
 * the font is 1.3x larger while the badge + size take more room too, so
 * it cut to "Hig…" (Paparazzi downloadsDownloadingDeviceRowLargeFont).
 * The painted line drops the word " bitrate" above 1.0x — the badge
 * already carries the resolution ("1080p") and the tier ("High") is what
 * the remainder adds; the spoken sentence (the row's contentDescription,
 * built from the full label) still says "High bitrate", so TalkBack loses
 * nothing. A remainder that does not end in " bitrate" paints unchanged
 * — the ellipsis is the fallback, as before. Pure string work, like
 * qualityBadgeParts.
 * (Not a 2-line fix: the Library title 2-line attempt was proven not to
 * work and reverted — the meta line stays one line.)
 */
internal fun metaRestForFontScale(rest: String, fontScale: Float): String =
    if (fontScale > 1.0f) rest.removeSuffix(" bitrate") else rest

/**
 * Screenshot pass 2 (30 Nov 2026): a bare tier word + " quality" is the
 * whole remainder ("Standard quality") and it ellipsizes to "Standard qu…"
 * in the narrow column — the word "quality" adds nothing the row does not
 * already say (the badge and the size carry the quality story). A
 * single-word tier drops the suffix at every font scale; anything longer
 * paints unchanged. Pure string work, like qualityBadgeParts. The spoken
 * line keeps the full label via the row's contentDescription.
 */
internal fun shortenQualityRest(rest: String): String {
    if (!rest.endsWith(" quality")) return rest
    val tier = rest.removeSuffix(" quality").trim()
    return if (tier.isNotBlank() && ' ' !in tier) tier else rest
}

/**
 * Spacious pass (7 Dec 2026): the attempt + saved-bytes fold — one line
 * ("Attempt 2 · 300 MB of 1.3 GB · 23%") on a paused/failed row, instead
 * of an attempt line stacked over a saved line. Either half may be
 * absent; null when there is nothing to say at all. The [deviceAttemptLine]
 * / [keepAttemptLine] wordings stay the single source of truth.
 */
internal fun attemptAndSavedLine(attempt: String?, saved: String?): String? = when {
    attempt != null && saved != null -> "$attempt · $saved"
    attempt != null -> attempt
    saved != null -> saved
    else -> null
}

/**
 * Spacious pass (7 Dec 2026): the determinate/indeterminate progress bar
 * with the pause action docked at its right end — a 40dp glyph in a 48dp
 * target, vertically centred on the 6dp bar. Used by the downloading
 * branches of both row kinds; stalled rows keep the bar alone.
 */
@Composable
private fun ProgressBarWithPause(
    progress: (() -> Float)?,
    onPause: () -> Unit,
    pauseSource: MutableInteractionSource,
    pauseDescription: String,
) {
    Row(
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(RaddTokens.Space.Xs),
    ) {
        if (progress != null) {
            LinearProgressIndicator(
                progress = progress,
                modifier = Modifier.weight(1f).height(6.dp),
                color = MaterialTheme.colorScheme.primary,
                trackColor = MaterialTheme.colorScheme.surfaceVariant,
                strokeCap = StrokeCap.Round,
            )
        } else {
            LinearProgressIndicator(
                modifier = Modifier.weight(1f).height(6.dp),
                color = MaterialTheme.colorScheme.primary,
                trackColor = MaterialTheme.colorScheme.surfaceVariant,
                strokeCap = StrokeCap.Round,
            )
        }
        IconButton(
            onClick = onPause,
            interactionSource = pauseSource,
            modifier = Modifier
                .size(48.dp)
                .pressScale(pauseSource)
                .semantics { contentDescription = pauseDescription },
        ) {
            Icon(
                painter = painterResource(R.drawable.ic_player_pause),
                contentDescription = null,
                modifier = Modifier.size(40.dp),
            )
        }
    }
}

/** D12: a failed keep names its attempt — "Attempt 2 of 6" (the engine caps retries at 6). Null when the count was never recorded. The display is capped at the max too: rows written before the loop fix can still carry 7+, and the screen never prints above 6. */
internal fun keepAttemptLine(attempt: Int): String? =
    if (attempt > 0) "Attempt ${attempt.coerceAtMost(RetryPolicy.MAX_ATTEMPTS)} of ${RetryPolicy.MAX_ATTEMPTS}" else null

/** D12: a failed device file names its attempt — "Attempt 2". No cap exists on this side, so none is printed. Null when the count was never recorded. */
internal fun deviceAttemptLine(attempts: Int): String? =
    if (attempts > 0) "Attempt $attempts" else null

/**
 * D15: the finished row's jade check — it draws in with the S7 spatial
 * spring the moment the row lands finished, so the completion feels
 * finished, not just stopped. Reduced motion: no pop, the check is simply
 * there.
 */
@Composable
private fun DoneCheck(modifier: Modifier = Modifier) {
    val reduceMotion = rememberReduceMotion()
    val scale = remember { Animatable(if (reduceMotion) 1f else 0.6f) }
    LaunchedEffect(Unit) {
        if (!reduceMotion) scale.animateTo(1f, animationSpec = RaddMotion.fastSpatial())
    }
    Icon(
        painter = painterResource(R.drawable.ic_action_check),
        contentDescription = null,
        tint = MaterialTheme.colorScheme.primary,
        modifier = modifier
            .size(24.dp)
            .graphicsLayer(scaleX = scale.value, scaleY = scale.value),
    )
}

/** D21: quality as a badge, never truncating text — a tonal chip, with the size beside it in the meta line.
 * P2-chip2027: a badge, not a filter chip — it keeps the pill
 * ([RaddTokens.Shape.Pill]) deliberately. The 8dp [RaddTokens.Shape.Chip]
 * token is the filter-chip shape; a badge that followed it by accident
 * would read as a filter. */
@Composable
private fun QualityBadge(quality: String) {
    // Audit Q3 (1 Dec 2026): the same neutral treatment as the Detail
    // Download button — the tonal secondaryContainer is coral, which reads
    // as an error on a quality label. Neutral dark pill, jade text.
    Box(
        modifier = Modifier
            .clip(RaddTokens.Shape.Pill)
            .background(MaterialTheme.colorScheme.surfaceContainerHigh)
            .padding(
                horizontal = RaddTokens.Space.Xs,
                vertical = RaddTokens.Space.Micro,
            ),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text = quality,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.primary,
            maxLines = 1,
        )
    }
}

/**
 * One meta line: the quality badge when the label carries one, then the
 * rest of the label + the file size — short, word-safe, never truncated
 * mid-word ("1080p…" died with the badge). The line keeps its own node
 * (and its spoken "title — label" line) so the run-9 label tests still
 * read it exactly.
 */
@Composable
private fun DownloadMetaLine(
    printLabel: String?,
    printLabelDescription: String,
    sizeText: String?,
) {
    val (badge, rest) = qualityBadgeParts(printLabel)
    Row(
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(RaddTokens.Space.Xs),
        modifier = Modifier
            .fillMaxWidth()
            .semantics { contentDescription = printLabelDescription },
    ) {
        badge?.let { QualityBadge(it) }
        // The remainder flexes (weight) so the size is never the part the
        // ellipsis eats: joining them into one string truncated the size
        // to "·…" on rows with action buttons (Paparazzi, 07cae2c3). The
        // size is a separate node that always paints in full — it is the
        // only place the total shows on a gated or ready row.
        if (rest != null) {
            Text(
                // Round 5: metaRestForFontScale shortens the remainder
                // above 1.0x ("High bitrate" → "High") — at 1.3x it cut
                // to "Hig…" even at 11sp; the spoken line keeps the full
                // label via the row's contentDescription. shortenQualityRest
                // drops a bare " quality" at every scale ("Standard
                // quality" → "Standard") — screenshot pass 2 (30 Nov 2026)
                // caught it ellipsizing to "Standard qu…".
                metaRestForFontScale(shortenQualityRest(rest), LocalDensity.current.fontScale),
                // labelSmall (11sp) — the remainder is descriptive text, and
                // at bodySmall it needed ~80px against ~71px available, so
                // it cut to "High bit…". 11sp is the meta line's original
                // size; the badge and the size stay at bodySmall.
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.weight(1f),
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
        sizeText?.let {
            Text(
                it,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
            )
        }
    }
}

/**
 * D19: what a swipe does on one row. Start-to-end (swipe right) is the
 * pause/resume toggle; end-to-start (swipe left) is the destructive
 * action — cancel, delete or dismiss, the same action the row's × runs.
 * Either side may be null (a queued row has nothing to pause), and a null
 * side disables that swipe direction. The swipe is a gesture shortcut,
 * never gesture-only: every action stays on a button too.
 */
private data class SwipeActions(
    val startToEnd: (() -> Unit)?,
    val startIconRes: Int?,
    val endToStart: (() -> Unit)?,
    val endIconRes: Int?,
)

private fun downloadSwipeActions(row: DownloadRow, viewModel: DownloadsViewModel): SwipeActions =
    when (row) {
        is DownloadRow.Device -> {
            val item = row.download
            SwipeActions(
                startToEnd = when (item.state) {
                    DeviceDownloadState.DOWNLOADING -> { { viewModel.pauseDownload(item) } }
                    DeviceDownloadState.PAUSED,
                    DeviceDownloadState.FAILED,
                    DeviceDownloadState.PARTIAL -> { { viewModel.resumeDownload(item) } }
                    else -> null
                },
                startIconRes = when (item.state) {
                    DeviceDownloadState.DOWNLOADING -> R.drawable.ic_player_pause
                    DeviceDownloadState.PAUSED,
                    DeviceDownloadState.FAILED,
                    DeviceDownloadState.PARTIAL -> R.drawable.ic_player_play_filled
                    else -> null
                },
                endToStart = { viewModel.removeDownload(item) },
                endIconRes = R.drawable.ic_action_close,
            )
        }
        is DownloadRow.Keep -> {
            val item = row.item
            SwipeActions(
                startToEnd = when (item.state) {
                    KeepState.DOWNLOADING -> { { viewModel.pause(item) } }
                    KeepState.PAUSED -> { { viewModel.retry(item) } }
                    else -> null
                },
                startIconRes = when (item.state) {
                    KeepState.DOWNLOADING -> R.drawable.ic_player_pause
                    KeepState.PAUSED -> R.drawable.ic_player_play_filled
                    else -> null
                },
                endToStart = { viewModel.cancel(item) },
                endIconRes = R.drawable.ic_action_close,
            )
        }
    }

/**
 * D19: the swipe box around one download row. The swipe runs the action
 * and the row snaps back — it never dismisses the row itself, so a swipe
 * can never silently delete a download. The background names the action
 * while the finger is down: jade pause/play one way, danger × the other.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun SwipeableDownloadRow(
    swipeActions: SwipeActions,
    modifier: Modifier = Modifier,
    content: @Composable () -> Unit,
) {
    val dismissState = rememberSwipeToDismissBoxState(
        confirmValueChange = { value ->
            when (value) {
                SwipeToDismissBoxValue.StartToEnd -> swipeActions.startToEnd?.invoke()
                SwipeToDismissBoxValue.EndToStart -> swipeActions.endToStart?.invoke()
                SwipeToDismissBoxValue.Settled -> Unit
            }
            // The swipe is a shortcut, not a removal: always snap back.
            false
        },
    )
    SwipeToDismissBox(
        state = dismissState,
        modifier = modifier,
        backgroundContent = {
            val direction = dismissState.dismissDirection
            if (direction != SwipeToDismissBoxValue.Settled) {
                val toEnd = direction == SwipeToDismissBoxValue.StartToEnd
                Row(
                    modifier = Modifier
                        .fillMaxSize()
                        .clip(RaddTokens.Shape.Card)
                        .background(
                            if (toEnd) MaterialTheme.colorScheme.primaryContainer
                            else MaterialTheme.colorScheme.errorContainer,
                        )
                        .padding(horizontal = RaddTokens.Space.Lg),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = if (toEnd) Arrangement.Start else Arrangement.End,
                ) {
                    val iconRes = if (toEnd) swipeActions.startIconRes else swipeActions.endIconRes
                    iconRes?.let {
                        Icon(
                            painter = painterResource(it),
                            contentDescription = null,
                            tint = if (toEnd) MaterialTheme.colorScheme.onPrimaryContainer
                            else MaterialTheme.colorScheme.onErrorContainer,
                            modifier = Modifier.size(24.dp),
                        )
                    }
                }
            }
        },
        enableDismissFromStartToEnd = swipeActions.startToEnd != null,
        enableDismissFromEndToStart = swipeActions.endToStart != null,
    ) { content() }
}

/** "2.4 GB", "32 GB" — a whole number of gigabytes reads without its ".0". */
private fun formatGib(bytes: Long): String {
    val gib = bytes / 1_000_000_000.0
    return if (gib == gib.toLong().toDouble()) "${gib.toLong()} GB" else "%.1f GB".format(gib)
}
private fun formatMiB(bytes: Long): String = when {
    bytes >= 1_000_000_000 -> "%.1f GB".format(bytes / 1_000_000_000.0)
    bytes >= 1_000_000 -> "%.0f MB".format(bytes / 1_000_000.0)
    else -> "%.0f KB".format(bytes / 1_000.0)
}
