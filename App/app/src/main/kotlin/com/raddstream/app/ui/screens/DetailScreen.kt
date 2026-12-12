package com.raddstream.app.ui.screens

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.AnimatedVisibilityScope
import androidx.compose.animation.ExperimentalSharedTransitionApi
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.SharedTransitionScope
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.snap
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.scaleIn
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.LinearWavyProgressIndicator
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.relocation.BringIntoViewRequester
import androidx.compose.foundation.relocation.bringIntoViewRequester
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.asPaddingValues
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.displayCutout
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.SnackbarResult
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.blur
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalInspectionMode
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.mediarouter.app.MediaRouteButton
import coil3.ImageLoader
import com.google.android.gms.cast.framework.CastButtonFactory
import androidx.core.content.ContextCompat
import androidx.hilt.navigation.compose.hiltViewModel
import com.raddstream.app.R
import com.raddstream.app.brand.Brand
import com.raddstream.app.images.ImageSurface
import com.raddstream.app.network.models.Post
import com.raddstream.app.network.models.PostDetail
import com.raddstream.app.network.models.WireText
import com.raddstream.app.network.models.parseCastNames
import com.raddstream.app.ui.components.CapabilityChip
import com.raddstream.app.ui.components.CastRow
import com.raddstream.app.ui.components.CatalogImage
import com.raddstream.app.ui.components.FallbackTone
import com.raddstream.app.ui.components.DetailBodySkeleton
import com.raddstream.app.ui.components.DetailSkeleton
import com.raddstream.app.ui.components.ErrorState
import com.raddstream.app.ui.components.ImageFallbackCard
import com.raddstream.app.ui.components.InlineLoadFailure
import com.raddstream.app.ui.components.PosterRailSkeleton
import com.raddstream.app.ui.components.detailPrefetchUrls
import com.raddstream.app.ui.components.isKnownLanguage
import com.raddstream.app.ui.components.MediaRail
import com.raddstream.app.ui.components.Pill
import com.raddstream.app.ui.components.PosterCard
import com.raddstream.app.ui.components.UserWords
import com.raddstream.app.ui.components.RatingBadge
import com.raddstream.app.ui.components.SectionHeader
import com.raddstream.app.ui.components.SeeAllButton
import com.raddstream.app.ui.components.prefetchPosterArt
import com.raddstream.app.ui.components.rememberReduceMotion
import com.raddstream.app.ui.layout.CardGeometry
import com.raddstream.app.player.LadderForScope
import com.raddstream.app.player.QualityOption
import com.raddstream.app.ui.navigation.DeepLinks
import com.raddstream.app.ui.theme.PressHaptics
import com.raddstream.app.ui.theme.RaddMotion
import com.raddstream.app.ui.theme.RaddSuccess
import com.raddstream.app.ui.theme.brandSp
import com.raddstream.app.ui.theme.pressScale
import com.raddstream.app.ui.theme.rememberArtworkAccent
import com.raddstream.app.ui.components.isWhiteLogoArt
import com.raddstream.app.data.downloads.DeviceDownloadState
import com.raddstream.app.viewmodel.DOWNLOAD_PREPARING_LABEL
import com.raddstream.app.viewmodel.DetailDownloadAction
import com.raddstream.app.viewmodel.DetailDownloadProgress
import com.raddstream.app.viewmodel.DetailNavigationEvent
import com.raddstream.app.viewmodel.DetailViewModel
import com.raddstream.app.viewmodel.EpisodeGroup
import com.raddstream.app.viewmodel.EpisodeProgress
import com.raddstream.app.viewmodel.QualitySheetMode
import com.raddstream.app.viewmodel.QualitySheetRow
import com.raddstream.app.viewmodel.QualitySheetState
import com.raddstream.app.viewmodel.RankedPrint
import com.raddstream.app.viewmodel.detailDownloadActionFor
import com.raddstream.app.viewmodel.detailDownloadStateLabel
import com.raddstream.app.viewmodel.downloadMorphDescriptionFor
import com.raddstream.app.viewmodel.downloadMorphTextFor
import com.raddstream.app.network.models.Resolution
import com.raddstream.app.viewmodel.ResumePoint
import com.raddstream.app.viewmodel.SHEET_BAND_ORDER
import com.raddstream.app.viewmodel.SeasonGroup
import com.raddstream.app.viewmodel.SeriesDownloadKind
import com.raddstream.app.viewmodel.SeriesDownloadRow
import com.raddstream.app.viewmodel.bandDisplayName
import com.raddstream.app.viewmodel.bestForLine
import com.raddstream.app.viewmodel.formatRuntimeMinutes
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

@OptIn(ExperimentalMaterial3Api::class, ExperimentalSharedTransitionApi::class)
@Composable
fun DetailScreen(
    onBackClick: () -> Unit,
    onPlayStream: (streamId: String, title: String) -> Unit,
    /** A link the server calls a page: show the provider's own page rather than fail quietly. */
    onOpenProviderPage: (streamId: String, title: String) -> Unit = { _, _ -> },
    onOpenDownloads: () -> Unit = {},
    /** 2-button detail (Nov 2026): play a file already on this device ("✓ Downloaded"). */
    onPlayLocal: (uri: String, title: String, startMs: Long) -> Unit = { _, _, _ -> },
    /**
     * DT-2 (Dec 2026): the season sub-page's entry point, restored —
     * the Detail season header's "See all" opens [SeasonScreen] for
     * the selected season (the tile grid + batch episode download).
     * The inline dropdown + episode list stay the page's own way to
     * browse episodes; the sub-page is the compact way through a
     * 100+ episode season.
     */
    onOpenSeason: (Int) -> Unit = {},
    /** An actor in the cast row: open that actor's page. */
    onActorClick: (String) -> Unit = {},
    /** F18: tap on a tile in the Similar titles rail. */
    onPostClick: (Post) -> Unit = {},
    /** Detail review (Nov 2026, P1): the audio line opens Languages. */
    onOpenLanguages: () -> Unit = {},
    // Home fix (Nov 2026): direct play — the rail tile's play button opens
    // Detail with autoplay, so the tap starts the title instead of landing
    // on the two buttons. False everywhere else: the hero's Watch Now and
    // the shuffle still land on the two buttons, and the viewer presses
    // Play, once. An explicit play tap is the only route that sets this.
    autoplay: Boolean = false,
    // 2-button detail (Nov 2026): autoplay on detail open is OFF — the
    // viewer presses Play, once, and the player starts. (The hero's
    // Watch Now and the shuffle Play Something land here too, on the
    // two buttons, instead of starting playback on arrival.)
    viewModel: DetailViewModel = hiltViewModel(),
    /**
     * Round 6 motion infra: the shared-transition scopes the NavHost
     * passes in from its SharedTransitionLayout. Null outside navigation
     * (Paparazzi previews, tests) — sharedElement() calls no-op and the
     * hero renders exactly as before, with no shared element.
     */
    sharedTransitionScope: SharedTransitionScope? = null,
    animatedVisibilityScope: AnimatedVisibilityScope? = null,
) {
    val state by viewModel.uiState.collectAsState()
    val snackbarHostState = remember { SnackbarHostState() }
    val context = LocalContext.current
    // Home fix (Nov 2026): the direct-play trigger — one shot, when the
    // layout has loaded and Play is enabled. The layout is the gate: firing
    // before it loads would read as "no working link". Play disabled means
    // nothing playable was found, so there is nothing to fire — the viewer
    // just sees the detail, with no spurious message. The latch keeps it
    // to one fire: a recomposition, or a later layout refresh, must never
    // start playback a second time.
    //
    // Screenshot pass 3 (30 Nov 2026): the latch is rememberSaveable,
    // not remember. `autoplay` is a navigation argument — it survives
    // the trip to the player and back — but a plain remember does not:
    // popping back from the player recomposes Detail fresh, the latch
    // resets to false, and the effect fires again, re-pushing the
    // player. That is exactly what "Back to details does nothing" read
    // as on the pass: the pop ran, Detail re-pushed the player at once.
    // rememberSaveable rides the back-stack entry's saved state, so the
    // latch survives the return — and a genuinely new Detail entry (a
    // fresh navigation) still gets a fresh latch, as it should.
    var autoplayFired by rememberSaveable { mutableStateOf(false) }
    LaunchedEffect(autoplay, state.layout, state.playEnabled) {
        if (autoplay && !autoplayFired && state.layout != null && state.playEnabled) {
            autoplayFired = true
            viewModel.playPrimary()
        }
    }
    var pendingPermissionAction by remember { mutableStateOf<(() -> Unit)?>(null) }
    val permissionLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        val action = pendingPermissionAction
        pendingPermissionAction = null
        if (granted) action?.invoke()
        else Toast.makeText(
            context,
            "Storage access is needed to save videos in Movies/RaddStream.",
            Toast.LENGTH_LONG,
        ).show()
    }
    val notificationLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) {
        val action = pendingPermissionAction
        pendingPermissionAction = null
        // A denied notification still lets the download run; only the progress card is silent.
        action?.invoke()
    }

    fun requestNotificationsThen(action: () -> Unit) {
        val needsGrant = Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(
                context,
                Manifest.permission.POST_NOTIFICATIONS,
            ) != PackageManager.PERMISSION_GRANTED
        if (needsGrant) {
            pendingPermissionAction = action
            notificationLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        } else {
            action()
        }
    }

    fun downloadWithStoragePermission(action: () -> Unit) {
        val needsLegacyGrant = Build.VERSION.SDK_INT < Build.VERSION_CODES.Q &&
            ContextCompat.checkSelfPermission(
                context,
                Manifest.permission.WRITE_EXTERNAL_STORAGE,
            ) != PackageManager.PERMISSION_GRANTED
        if (needsLegacyGrant) {
            pendingPermissionAction = { requestNotificationsThen(action) }
            permissionLauncher.launch(Manifest.permission.WRITE_EXTERNAL_STORAGE)
        } else {
            requestNotificationsThen(action)
        }
    }

    LaunchedEffect(viewModel.navEvents) {
        viewModel.navEvents.collect { event ->
            when (event) {
                is DetailNavigationEvent.PlayStream -> {
                    // 2-button detail (Nov 2026): playback is under way, so
                    // the "Starting…" guard ends here — coming back from a
                    // failed player must never leave Play stuck on it.
                    viewModel.clearPlayStarting()
                    onPlayStream(event.streamId, event.title)
                }
                is DetailNavigationEvent.OpenProviderPage -> {
                    viewModel.clearPlayStarting()
                    onOpenProviderPage(event.streamId, event.title)
                }
                is DetailNavigationEvent.OpenExternal -> openInExternalPlayer(context, event.playUrl)
                is DetailNavigationEvent.PlayLocal -> onPlayLocal(event.uri, event.title, event.startMs)
                is DetailNavigationEvent.OpenDownloads -> onOpenDownloads()
                is DetailNavigationEvent.DownloadNeedsPermission ->
                    downloadWithStoragePermission { viewModel.retryLastDownload() }
            }
        }
    }

    LaunchedEffect(state.actionMessage) {
        state.actionMessage?.let { msg ->
            // 2-button detail (Nov 2026): the snackbar carries the action
            // the ViewModel named ("See downloads" / "Free space") — a tap
            // opens Downloads, and nothing ever navigates away on its own.
            val result = snackbarHostState.showSnackbar(
                message = msg,
                actionLabel = state.snackbarActionLabel,
            )
            if (result == SnackbarResult.ActionPerformed) {
                viewModel.onSnackbarAction()
            }
            viewModel.clearActionMessage()
        }
    }

    // Feel-instant S2: warm the backdrop + similar-rail posters when the
    // title lands, so the header and the rail below paint art, not shimmer.
    // Capped; the helper dedupes, and never runs on metered data the
    // viewer never granted. Keyed on the title and the rail, so a similar
    // load that lands after the title warms its own rows.
    LaunchedEffect(state.post?.id, state.similarTitles) {
        val urls = detailPrefetchUrls(state.post, state.similarTitles)
        if (urls.isNotEmpty()) {
            // Speed audit S-7 (Dec 2026): each URL warms at the size its
            // own tile requests — the first URL is the backdrop (hero
            // size) when the title has one, else the header poster
            // (detail-poster size); the rest are similar-rail posters.
            // One call at one size would warm the wrong copy for two of
            // the three.
            val first = urls.first()
            val firstSurface = if (state.post?.backdropList?.firstOrNull() == first) {
                ImageSurface.Hero
            } else {
                ImageSurface.DetailPoster
            }
            prefetchPosterArt(context, listOf(first), surface = firstSurface)
            prefetchPosterArt(context, urls.drop(1))
        }
    }

    var showReportDialog by remember { mutableStateOf(false) }
    var showMoreMenu by remember { mutableStateOf(false) }
    // Spacious pass (Dec 2026): the Similar scroll-to-rail used to live
    // in the utility row's More overflow; the row is gone, so the top-bar
    // More menu carries it now. The rail's bringIntoView requester still
    // lives in [DetailContent] — this counter is the signal that asks it
    // to scroll (0 = never asked).
    var similarScrollSignal by remember { mutableStateOf(0) }

    Scaffold(
        containerColor = MaterialTheme.colorScheme.background,
        snackbarHost = { SnackbarHost(snackbarHostState) },
        topBar = {
            TopAppBar(
                // Audit #25: the bar carries only the back arrow (and
                // actions). The title appears ONCE, next to the poster
                // below — the bar used to repeat it, so the screen read
                // its own name twice.
                // Detail review (Nov 2026, P1): the bar is transparent
                // and floats over the full-bleed hero — the content runs
                // edge-to-edge underneath it (detailContentPadding top
                // is 0), so the back and More targets are 40dp
                // translucent circles that read over any artwork, not an
                // opaque bar. The insets are explicit here (windowInsets
                // = 0): the status bar via statusBarsPadding, the camera
                // cutout horizontally — the bar's own defaults must not
                // double them.
                title = {},
                // Samsung RTL (v1.1.2, Issue 9): in landscape the camera
                // cutout sits on one side, and the Scaffold's insets do not
                // carry it — the back arrow must clear the hole, not sit
                // under it. The cutout inset is zero in portrait, so this
                // changes nothing there.
                modifier = Modifier
                    .statusBarsPadding()
                    .windowInsetsPadding(
                        WindowInsets.displayCutout.only(WindowInsetsSides.Horizontal),
                    ),
                windowInsets = WindowInsets(0.dp, 0.dp, 0.dp, 0.dp),
                navigationIcon = {
                    DetailTopBarTarget(onClick = onBackClick) {
                        Icon(painterResource(R.drawable.ic_player_back), contentDescription = "Back")
                    }
                },
                actions = {
                    if (!state.isLoading) {
                        // Spacious pass (Dec 2026): Save + Share live in
                        // the top-right corner now, as icon-only 48dp
                        // scrim circles — the utility row under the
                        // synopsis is gone, and nothing it carried is
                        // lost: Save/Share are here, Report/Similar
                        // stay in the More overflow below. Order:
                        // Save, Share, Cast (when a receiver exists),
                        // More — 8dp between circles. Saved is a
                        // filled heart in JADE primary (never the
                        // secondary tint — it reads coral/red);
                        // unsaved is the outline heart in onSurface.
                        // Only once a title is actually on screen — the
                        // Kids-block refusal page shows no title
                        // actions at all, and an error page has no
                        // title to save or share.
                        if (state.post != null && !state.kidsBlocked) {
                            DetailTopBarTarget(onClick = viewModel::toggleFavorite) {
                                Icon(
                                    painterResource(
                                        if (state.isFavorite) R.drawable.ic_action_favorite_filled
                                        else R.drawable.ic_action_favorite_border,
                                    ),
                                    contentDescription = favoriteActionLabel(state.isFavorite),
                                    tint = if (state.isFavorite) {
                                        MaterialTheme.colorScheme.primary
                                    } else {
                                        MaterialTheme.colorScheme.onSurface
                                    },
                                )
                            }
                            Spacer(Modifier.width(8.dp))
                            // MM top-10 #4: Follow joins the glass cluster —
                            // series only (a movie has no new episodes to
                            // follow), jade bell once followed, outline
                            // otherwise. Playlist and a title-level Watched
                            // toggle are NOT here: this app has no playlist
                            // feature and no title-level watched toggle
                            // (watched state is per-episode progress), so
                            // those two circles cannot be built as specified.
                            if (state.layout?.isSeriesLike == true) {
                                DetailTopBarTarget(onClick = viewModel::toggleFollow) {
                                    Icon(
                                        painterResource(R.drawable.ic_action_notifications),
                                        contentDescription = if (state.isFollowed) "Following series" else "Follow series",
                                        tint = if (state.isFollowed) {
                                            MaterialTheme.colorScheme.primary
                                        } else {
                                            MaterialTheme.colorScheme.onSurface
                                        },
                                    )
                                }
                                Spacer(Modifier.width(8.dp))
                            }
                            state.post?.let { post ->
                                DetailTopBarTarget(onClick = { shareTitle(context, post) }) {
                                    Icon(
                                        painterResource(R.drawable.ic_action_share_filled),
                                        contentDescription = "Share",
                                        tint = MaterialTheme.colorScheme.onSurface,
                                    )
                                }
                                Spacer(Modifier.width(8.dp))
                            }
                            // UI-2027 lane 2: Dislike joins the glass cluster —
                            // the 360 audit found the top corner had no dislike
                            // control. Same thumbs vote as the row's
                            // (setTitleThumb): tap thumb-down to dislike, tap
                            // again to clear; jade when disliked, onSurface
                            // otherwise. Only once a title is on screen, like
                            // Save and Share above.
                            DetailTopBarTarget(onClick = { viewModel.setTitleThumb(-1) }) {
                                Icon(
                                    painterResource(R.drawable.ic_action_thumb_down),
                                    contentDescription = if (state.titleThumb == -1) "Disliked" else "Dislike",
                                    tint = if (state.titleThumb == -1) {
                                        MaterialTheme.colorScheme.primary
                                    } else {
                                        MaterialTheme.colorScheme.onSurface
                                    },
                                )
                            }
                            Spacer(Modifier.width(8.dp))
                        }
                        // Detail redesign (Nov 2026): Cast lives here now,
                        // not in the player — the player is for watching,
                        // this page is for choosing. The icon shows only
                        // when a receiver is actually found and the server
                        // switch is on (state.castAvailable); most viewers
                        // never see it at all. Tapping it opens the
                        // framework's picker; the pick itself is a session,
                        // and Play then hands the title to the TV.
                        if (state.castAvailable) {
                            DetailCastButton()
                            Spacer(Modifier.width(8.dp))
                        }
                        // Detail redesign (Nov 2026): no competitor puts
                        // a report affordance in the top bar of a title
                        // page. The function stays — it lives in the More
                        // overflow now, one tap further from the title.
                        // Spacious pass (Dec 2026): the utility row is
                        // gone, so the More menu is the only home for
                        // Report — and for Similar, which scrolls to
                        // the "More Like This" rail below.
                        Box {
                            DetailTopBarTarget(onClick = { showMoreMenu = true }) {
                                Icon(
                                    painterResource(R.drawable.ic_player_more),
                                    contentDescription = "More options",
                                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                            DropdownMenu(
                                expanded = showMoreMenu,
                                onDismissRequest = { showMoreMenu = false },
                            ) {
                                // P0-8 (Nov 2026): "Restart" lives here now,
                                // not beside Play — Play itself reads
                                // "Resume…" while a resume exists, and the
                                // restart is a deliberate choice, not a peer
                                // of the primary action. Only while a resume
                                // exists to restart from.
                                if (state.resume != null && state.resumePlayable) {
                                    DropdownMenuItem(
                                        text = { Text("Restart") },
                                        onClick = {
                                            showMoreMenu = false
                                            viewModel.removeProgress()
                                        },
                                    )
                                }
                                DropdownMenuItem(
                                    text = { Text("Report broken stream") },
                                    onClick = {
                                        showMoreMenu = false
                                        showReportDialog = true
                                    },
                                )
                                // Spacious pass (Dec 2026): Similar moved
                                // here from the deleted utility row's
                                // overflow — same depth (More → Similar),
                                // same scroll to the "More Like This"
                                // rail, only when the rail has titles.
                                if (state.similarTitles.isNotEmpty()) {
                                    DropdownMenuItem(
                                        text = { Text("Similar") },
                                        leadingIcon = {
                                            Icon(
                                                painterResource(R.drawable.ic_action_star),
                                                contentDescription = null,
                                            )
                                        },
                                        onClick = {
                                            showMoreMenu = false
                                            similarScrollSignal++
                                        },
                                        modifier = Modifier.semantics { contentDescription = "Show similar titles" },
                                    )
                                }
                            }
                        }
                    }
                },
                colors = TopAppBarDefaults.topAppBarColors(
                    containerColor = Color.Transparent,
                    scrolledContainerColor = Color.Transparent,
                ),
            )
        },
    ) { paddingValues ->
        // Issue 9: the safe-drawing insets (system bars + display cutout)
        // are what keep the content off the camera hole and the system
        // navigation in landscape; the Scaffold's padding alone does not
        // carry the cutout. Every state of this screen goes through the
        // same padding, so the skeleton and the error state cannot sit
        // under the cutout either.
        val safeDrawingPadding = WindowInsets.safeDrawing.asPaddingValues()
        val layoutDirection = LocalLayoutDirection.current
        val detailPadding = detailContentPadding(paddingValues, safeDrawingPadding, layoutDirection)
        val post = state.post
        // Feel-instant S4, read once: `state` is a delegated property, so
        // the branch below cannot smart-cast `state.optimisticDetail` —
        // this local is what the hero actually receives.
        val optimistic = state.optimisticDetail
        when {
            // Feel-instant S4: the tap already knows the title — paint the
            // real hero from the row, and skeleton only the body the fetch
            // still owes. The warm + fetch run underneath; the header never
            // waits for them.
            state.isLoading && optimistic != null -> Column(
                Modifier.padding(detailPadding),
            ) {
                DetailHeroSection(
                    post = optimistic,
                    seasonCount = 0,
                    includedPill = null,
                    pageSides = Modifier.padding(horizontal = 16.dp),
                    matchPercent = state.matchPercent,
                    sharedElementKey = viewModel.sharedElementKey,
                    sharedTransitionScope = sharedTransitionScope,
                    animatedVisibilityScope = animatedVisibilityScope,
                )
                Spacer(Modifier.height(16.dp))
                DetailBodySkeleton()
            }
            state.isLoading -> DetailSkeleton(Modifier.padding(detailPadding))
            // MX #7 — Kids Lock: the refused title. No title, no poster, no
            // Play, no retry — only the words and the way back. A retry
            // would only block again, so there is none.
            state.kidsBlocked -> Column(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(detailPadding),
            ) {
                Box(
                    modifier = Modifier.fillMaxWidth().weight(1f),
                    contentAlignment = Alignment.Center,
                ) {
                    Column(
                        modifier = Modifier.verticalScroll(rememberScrollState()),
                        horizontalAlignment = Alignment.CenterHorizontally,
                    ) {
                        Icon(
                            painter = painterResource(R.drawable.ic_action_lock),
                            contentDescription = null,
                            tint = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.size(48.dp),
                        )
                        Spacer(Modifier.height(16.dp))
                        Text(
                            text = "Not available in Kids Mode",
                            style = MaterialTheme.typography.headlineSmall,
                            color = MaterialTheme.colorScheme.onBackground,
                            textAlign = TextAlign.Center,
                        )
                        Spacer(Modifier.height(8.dp))
                        Text(
                            text = "This title isn't in the kids' collection. Ask a parent to turn Kids Mode off to watch it.",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            textAlign = TextAlign.Center,
                        )
                        Spacer(Modifier.height(24.dp))
                        OutlinedButton(onClick = onBackClick) {
                            Text("Back to browse")
                        }
                    }
                }
            }
            state.error != null && post == null -> Column(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(detailPadding),
            ) {
                // F9 (Batch B): the failure names the title when the list row
                // is still in this process — a poster + title above the error,
                // instead of a bare "Couldn't load this title" for a title the
                // viewer was just looking at.
                state.fallbackPost?.let { fallback ->
                    DetailErrorHeader(post = fallback)
                    Spacer(Modifier.height(16.dp))
                }
                // D6 (screenshot-fix 2026-11-16): the error block centres in
                // the space below the header instead of hugging the top and
                // leaving a black void under the actions. The block scrolls
                // inside its own box, so a small screen or large font never
                // clips it.
                Box(
                    modifier = Modifier.fillMaxWidth().weight(1f),
                    contentAlignment = Alignment.Center,
                ) {
                    Column(
                        modifier = Modifier.verticalScroll(rememberScrollState()),
                        horizontalAlignment = Alignment.CenterHorizontally,
                    ) {
                        ErrorState(
                            title = "Couldn't load this title",
                            message = state.error ?: "Unable to load title.",
                            onRetry = viewModel::loadDetail,
                            // F9 (Batch A): a failed title needs a way out that is not
                            // "retry forever" — back to browse. The message itself is
                            // already specific by error type (see friendlyNetworkError in
                            // the ViewModel: offline, timeout, 429, 404 and 5xx each get
                            // their own words); this branch only adds the exit.
                            secondaryLabel = "Back to browse",
                            onSecondary = onBackClick,
                            fillScreen = false,
                            modifier = Modifier.fillMaxWidth(),
                        )
                        Spacer(Modifier.height(4.dp))
                        TextButton(
                            onClick = { showReportDialog = true },
                            modifier = Modifier
                                .align(Alignment.CenterHorizontally)
                                .heightIn(min = 48.dp)
                                .testTag("detail_report_broken_button"),
                        ) {
                            Text("Report broken stream")
                        }
                        // D6: one honest line about the usual cause — a big
                        // title on a slow connection — so the screen answers
                        // the "why" instead of only offering Retry.
                        Text(
                            text = "Titles are large files — a weak signal is the usual cause. Retry when your connection is steadier.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            textAlign = TextAlign.Center,
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(top = 12.dp, start = 24.dp, end = 24.dp),
                        )
                    }
                }
            }
            // UI-2027 lane 2: loaded content fades in over 175 ms instead
            // of snapping — the skeleton already matches the layout, so
            // the fade is the only change of state. Reduced motion gets a
            // 30 ms crossfade, never the full fade.
            post != null -> AnimatedVisibility(
                visible = true,
                enter = if (rememberReduceMotion()) fadeIn(tween(30)) else fadeIn(tween(175)),
                exit = fadeOut(tween(150)),
            ) {
                DetailContent(
                post = post,
                seasons = state.layout?.seasons ?: emptyList(),
                workPrints = state.layout?.workPrints ?: emptyList(),
                isSeries = state.layout?.isSeriesLike ?: false,
                resume = state.resume.takeIf { state.resumePlayable },
                includedPill = state.includedPill,
                deadEndReason = state.deadEndReason,
                // 2-button detail (Nov 2026): exactly two buttons — Play
                // and Download — and the labels, the enabled state and the
                // hints all come from the ViewModel, computed from the same
                // state the tap decision reads. The quality cards and the
                // print cards are gone from this page.
                playLabel = state.playLabel,
                playEnabled = state.playEnabled,
                playStarting = state.playStarting,
                // DT-1: the determinate arc + stage label while a Play
                // tap resolves — published by the ViewModel, cleared on
                // navigation or failure.
                playProgress = state.playProgress,
                playStage = state.playStage,
                onPlayPrimary = viewModel::playPrimary,
                downloadLabel = state.downloadLabel,
                downloadEnabled = state.downloadEnabled,
                onDownloadPrimary = { downloadWithStoragePermission { viewModel.onDownloadPrimary() } },
                // Spacious progress lane: the inline progress row rides
                // under the actions; a tap opens Downloads, the row's
                // action button pauses / resumes in place.
                downloadProgress = state.downloadProgress,
                onPauseDownload = viewModel::pauseActiveDownload,
                onResumeDownload = viewModel::resumeActiveDownload,
                onOpenDownloads = onOpenDownloads,
                playHint = state.playHint,
                downloadHint = state.downloadHint,
                onTryAgain = viewModel::tryAgainPlay,
                videoQualityText = state.videoQualityText,
                // DT-2 (Dec 2026): restored — the season header's
                // "See all" opens the sub-page for the selected
                // season; the inline list stays the page's own way
                // to browse episodes.
                onOpenSeason = onOpenSeason,
                // P1-8 (Nov 2026): the season the dropdown shows — the
                // ViewModel publishes the next unwatched season first,
                // then the resume season, then Season 1; a tap in the
                // dropdown re-publishes it. The episode row plays at
                // the episode's own band (its pick, the Video-row pick,
                // then Auto); the download icon opens that episode's
                // quality sheet instead of saving the recommended band
                // silently. The sheet's own row taps go through the
                // storage-permission wrapper (see the sheet wiring
                // below), so opening the sheet needs none here.
                episodeProgress = state.episodeProgress,
                episodeRowSeason = state.episodeRowSeason,
                nextEpisode = state.nextEpisode,
                onPlayEpisode = viewModel::playEpisodeAtPreferredBand,
                onDownloadEpisode = viewModel::openEpisodeDownloadSheet,
                episodeQualityLabel = viewModel::episodePlayBandLabel,
                onEpisodeQualityClick = viewModel::openEpisodePlaySheet,
                episodeHasDownload = viewModel::episodeHasDownloadCopy,
                // P1-8 (Nov 2026): a whole-season file is one video, not
                // episodes — the inline pack row plays / keeps it through
                // the same print calls the season sub-page used.
                onPlayPack = viewModel::playPrint,
                onDownloadPack = { print ->
                    downloadWithStoragePermission { viewModel.keepPrint(print) }
                },
                onSelectEpisodeRowSeason = viewModel::selectEpisodeRowSeason,
                castPhotos = state.castPhotos,
                onActorClick = onActorClick,
                similarTitles = state.similarTitles,
                similarLoading = state.similarLoading,
                similarLoadCause = state.similarLoadCause,
                onRetrySimilar = viewModel::retrySimilarTitles,
                onPostClick = onPostClick,
                reloadError = state.error,
                onRetryReload = viewModel::loadDetail,
                isFavorite = state.isFavorite,
                onToggleFavorite = viewModel::toggleFavorite,
                matchPercent = state.matchPercent,
                onShare = {
                    shareTitle(context, post)
                },
                onReport = { showReportDialog = true },
                browseSimilarSignal = similarScrollSignal,
                onOpenLanguages = onOpenLanguages,
                // P1-6 (Nov 2026): the quality selector — the "Video:"
                // row names the pick and opens the browse sheet; a locked
                // band answers with the one upgrade affordance, never a
                // chip. Play and Download act on the pick.
                qualityOptions = state.qualityOptions,
                lockedQualityBands = state.lockedQualityBands,
                selectedBand = state.selectedBand,
                onOpenQualitySheet = viewModel::openQualityBrowseSheet,
                onLockedQualityBand = viewModel::onLockedQualityRow,
                contentPadding = detailPadding,
                sharedElementKey = viewModel.sharedElementKey,
                sharedTransitionScope = sharedTransitionScope,
                animatedVisibilityScope = animatedVisibilityScope,
                )
            }
        }
    }

    if (showReportDialog) {
        ReportBrokenStreamDialog(
            isSubmitting = state.isReportingIssue,
            onSubmit = { reason ->
                viewModel.reportBrokenStream(reason)
                showReportDialog = false
            },
            onDismiss = { showReportDialog = false },
        )
    }

    // 2-button detail (Nov 2026): the quality sheet. One component,
    // three modes: DOWNLOAD still opens one from this page (choosing a
    // file to save needs a choice), BROWSE only picks a band, and PLAY
    // is no longer opened here — the first tap plays at once (APP-01,
    // Phase 4). The sheet closes the moment a row is tapped, and the
    // action starts at once — except BROWSE, which only selects.
    state.qualitySheet?.let { sheet ->
        DetailQualitySheet(
            sheet = sheet,
            onPlayOption = { option -> viewModel.playSheetOption(option) },
            onDownloadOption = { option ->
                downloadWithStoragePermission { viewModel.downloadSheetOption(option) }
            },
            onSeriesRow = { kind ->
                downloadWithStoragePermission { viewModel.downloadSeriesRow(kind) }
            },
            onBatchBand = { band -> viewModel.startBatchDownload(band) },
            onLockedRow = viewModel::onLockedQualityRow,
            onDismiss = viewModel::dismissQualitySheet,
            onSelectOption = { option -> viewModel.selectQualityBand(option.band) },
            onSelectAuto = { viewModel.selectQualityBand(LadderForScope.AUTO) },
            // Spacious progress lane: the sheet's per-rung rows show
            // their own rung's progress from the same ledger.
            downloadProgressByHandle = state.downloadProgressByHandle,
        )
    }

    // HLS-to-file (9 Dec 2026): the choice sheet for an HLS-only tap — "Keep in app"
    // or "Save as file". It only ever opens from the viewer's own download tap, and
    // dismissing it starts nothing. "Save as file" writes a public file, so it goes
    // through the storage-permission gate like every other download tap; the in-app
    // keep needs none.
    state.hlsDownloadChoice?.let { pending ->
        HlsDownloadChoiceSheet(
            printLabel = pending.printLabel,
            onKeepInApp = viewModel::chooseHlsKeepInApp,
            onSaveAsFile = { downloadWithStoragePermission { viewModel.chooseHlsSaveAsFile() } },
            onDismiss = viewModel::dismissHlsDownloadChoice,
        )
    }
}

/**
 * HLS-to-file (9 Dec 2026): the choice sheet for a segmented stream — two rows, one tap
 * each. "Keep in app" is the engine keep the tap would have started (offline play
 * inside the app); "Save as file" is a real video file in Movies/RaddStream, playable
 * outside the app. The sheet never opens unasked: only a direct download tap on an
 * HLS-only rung sets the state, and dismissing it starts nothing.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun HlsDownloadChoiceSheet(
    printLabel: String,
    onKeepInApp: () -> Unit,
    onSaveAsFile: () -> Unit,
    onDismiss: () -> Unit,
) {
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
    ) {
        HlsDownloadChoiceSheetBody(
            printLabel = printLabel,
            onKeepInApp = onKeepInApp,
            onSaveAsFile = onSaveAsFile,
        )
    }
}

/**
 * The sheet's content on its own, so the rows are pinned by a test without opening a
 * sheet (the report sheet does the same).
 */
@Composable
internal fun HlsDownloadChoiceSheetBody(
    printLabel: String,
    onKeepInApp: () -> Unit,
    onSaveAsFile: () -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 16.dp)
            .padding(bottom = 24.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text(
            text = "Save this video",
            style = MaterialTheme.typography.titleLarge,
            fontWeight = FontWeight.SemiBold,
        )
        Text(
            text = "This version streams in pieces${if (printLabel.isNotBlank()) " ($printLabel)" else ""}. Choose how to save it.",
            style = MaterialTheme.typography.bodyMedium,
        )
        Surface(
            onClick = onKeepInApp,
            shape = RoundedCornerShape(12.dp),
            tonalElevation = 2.dp,
        ) {
            Column(modifier = Modifier.fillMaxWidth().padding(16.dp)) {
                Text(
                    text = "Keep in app",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                )
                Text(
                    text = "Watch offline inside the app.",
                    style = MaterialTheme.typography.bodyMedium,
                )
            }
        }
        Surface(
            onClick = onSaveAsFile,
            shape = RoundedCornerShape(12.dp),
            tonalElevation = 2.dp,
        ) {
            Column(modifier = Modifier.fillMaxWidth().padding(16.dp)) {
                Text(
                    text = "Save as file",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                )
                Text(
                    text = "A real video file in Movies/RaddStream — play it in any player, share it.",
                    style = MaterialTheme.typography.bodyMedium,
                )
            }
        }
    }
}

/**
 * The report sheet: four reasons, one tap each. Tapping a reason submits
 * that reason as the report — the same [onSubmit] contract the free-text
 * dialog had, so the view-model call is unchanged — and the caller closes
 * the sheet. No free-text field: the mockup is categories only, and the
 * reason itself is the report.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun ReportBrokenStreamDialog(
    isSubmitting: Boolean,
    onSubmit: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    ModalBottomSheet(
        onDismissRequest = { if (!isSubmitting) onDismiss() },
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
    ) {
        ReportBrokenStreamSheetBody(
            isSubmitting = isSubmitting,
            onSubmit = onSubmit,
            onDismiss = onDismiss,
        )
    }
}

/**
 * The sheet's content on its own, so the reasons are pinned by a test
 * without opening a sheet (the check-in sheet does the same).
 */
@Composable
internal fun ReportBrokenStreamSheetBody(
    isSubmitting: Boolean,
    onSubmit: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    val reasons = listOf("Video won't play", "Wrong title", "Bad quality", "Something else")
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 16.dp)
            .padding(bottom = 24.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text(
            text = "Report a problem",
            style = MaterialTheme.typography.titleLarge,
            fontWeight = FontWeight.SemiBold,
        )
        for (reason in reasons) {
            Surface(
                onClick = { if (!isSubmitting) onSubmit(reason) },
                enabled = !isSubmitting,
                shape = RoundedCornerShape(16.dp),
                color = MaterialTheme.colorScheme.surfaceVariant,
            ) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .heightIn(min = 48.dp)
                        .padding(horizontal = 16.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Text(
                        reason,
                        style = MaterialTheme.typography.titleMedium,
                    )
                    Icon(
                        painterResource(R.drawable.ic_action_chevron_right),
                        contentDescription = null,
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
        TextButton(
            onClick = onDismiss,
            enabled = !isSubmitting,
            modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
        ) {
            Text("Cancel")
        }
    }
}

/**
 * The title this screen paints for a detail row: the server's display
 * title first, then the clean title, then the raw title — each stripped
 * of the year/language/type suffix the meta line already states (see
 * [UserWords.detailTitle]). One place, so the hero, the error header
 * and the report dialog can never disagree about the title's name.
 */
internal fun detailDisplayTitle(post: PostDetail): String =
    UserWords.detailTitle(
        displayTitle = post.displayTitleWire,
        cleanTitle = post.cleanTitle,
        title = post.title,
        year = post.year,
        contentType = post.contentType,
        languages = WireText.listOf(post.language),
    )

/** The same, for a list row used as the error header's fallback. */
internal fun detailDisplayTitle(post: Post): String =
    UserWords.detailTitle(
        displayTitle = post.displayTitleWire,
        cleanTitle = post.cleanTitle,
        title = post.title,
        year = post.year,
        contentType = post.contentType,
        languages = WireText.listOf(post.language),
    )

/**
 * The detail page's content padding, safe for landscape (Samsung RTL
 * v1.1.2, Issue 9). The page is a single portrait column, and in
 * landscape its full-width Play button ran off the right edge while the
 * system navigation overlapped it: the Scaffold's padding covers the
 * status and navigation bars, but not the display cutout — on a phone
 * whose camera hole sits mid-height on one side in landscape, the
 * content ran to the physical edge and under the hole.
 *
 * Every side takes the larger of the Scaffold's ask and the safe-drawing
 * inset (system bars + cutout), so the two are never double-counted: in
 * portrait the safe-drawing sides are zero and nothing changes; in
 * landscape the cutout side wins and the content clears it. The 40 dp of
 * breathing room stays on top of the bottom (Session 121, P-22: the
 * bottom VIP card sat half-hidden behind the system nav bar when this
 * was a fixed 40 dp while the Scaffold's own bottom padding was
 * ignored). Pure so the max-per-side rule is testable without a device.
 *
 * Detail review (Nov 2026, P1): the top is 0 — the page is edge-to-edge
 * now, and the transparent top bar floats over the full-bleed hero. The
 * bar carries its own status-bar inset (statusBarsPadding), so the
 * content needs no top offset at all.
 */
internal fun detailContentPadding(
    scaffoldPadding: PaddingValues,
    safeDrawingPadding: PaddingValues,
    layoutDirection: LayoutDirection,
    baseHorizontal: Dp = 16.dp,
    bottomBreathing: Dp = 24.dp,
): PaddingValues {
    // This Compose version (BOM 2024.06.00 / foundation-layout 1.7) has no
    // calculateStartPadding/calculateEndPadding on PaddingValues, so
    // start/end resolve through the left/right members: in LTR the start
    // side is the physical left, in RTL it is the physical right.
    val safeStart = if (layoutDirection == LayoutDirection.Ltr) {
        safeDrawingPadding.calculateLeftPadding(layoutDirection)
    } else {
        safeDrawingPadding.calculateRightPadding(layoutDirection)
    }
    val safeEnd = if (layoutDirection == LayoutDirection.Ltr) {
        safeDrawingPadding.calculateRightPadding(layoutDirection)
    } else {
        safeDrawingPadding.calculateLeftPadding(layoutDirection)
    }
    return PaddingValues(
        start = maxOf(baseHorizontal, safeStart),
        // Detail review (Nov 2026, P1): edge-to-edge — the transparent
        // top bar floats over the hero, so the content takes no top
        // offset. The sides and bottom keep the max-per-side rule above.
        top = 0.dp,
        end = maxOf(baseHorizontal, safeEnd),
        bottom = maxOf(
            scaffoldPadding.calculateBottomPadding(),
            safeDrawingPadding.calculateBottomPadding(),
        ) + bottomBreathing,
    )
}

/**
 * F9 (Batch B): the failed title, named. The poster + title + year from the
 * list row the viewer tapped, so the error screen is about *this* title
 * instead of a bare failure. No Play, no prints, no promises — the row is
 * the server's own but minutes old, and only the retry below can say what
 * the title actually holds now.
 */
/**
 * Metadata summary shown when Detail fails from a cached list row, built strictly
 * from already-known catalog fields without inventing absent values.
 */
internal fun detailErrorMetadataLine(post: Post): String? {
    val langs = WireText.listOf(post.language)
        .map { it.trim() }
        .filter(::isKnownLanguage)
        .take(2)
        .joinToString(", ")
        .takeIf { it.isNotBlank() }
    val parts = listOfNotNull(
        post.yearLabel,
        post.typeLabel,
        langs,
    )
    return parts.takeIf { it.isNotEmpty() }?.joinToString(" · ")
}

@Composable
private fun DetailErrorHeader(post: Post, modifier: Modifier = Modifier) {
    val title = detailDisplayTitle(post)
    val metaLine = remember(post) { detailErrorMetadataLine(post) }
    val rating = remember(post.imdbRating) { UserWords.displayRating(post.imdbRating) }
    val genres = remember(post.genreList) { post.genreList.take(3) }
    Row(
        modifier = modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(MaterialTheme.colorScheme.surfaceContainer)
            .padding(12.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        CatalogImage(
            url = post.posterUrl,
            contentDescription = null, // the title beside it says which title this is
            modifier = Modifier
                .width(72.dp)
                .aspectRatio(CardGeometry.POSTER_ASPECT)
                .clip(RoundedCornerShape(8.dp)),
            // Speed audit S-7 (Dec 2026): a 72 dp row thumb, not a rail tile.
            surface = ImageSurface.Thumb,
            fallbackLabel = null, // mark-only: the title beside it already says which title this is
        )
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(
                text = title,
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
            metaLine?.let {
                Text(
                    text = it,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            if (rating != null || genres.isNotEmpty()) {
                Row(
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    rating?.let { RatingBadge(rating = "$it IMDb") }
                    genres.take(2).forEach { genre -> CapabilityChip(genre) }
                }
            }
        }
    }
}

@Composable
@OptIn(ExperimentalFoundationApi::class, ExperimentalMaterial3Api::class)
internal fun DetailContent(
    post: PostDetail,
    seasons: List<SeasonGroup>,
    workPrints: List<RankedPrint>,
    isSeries: Boolean,
    /** The latest scope this device stopped in, if it has a print to play — else null.
     * Retained for API compatibility (tests + previews pass it): Play itself reads
     * "Resume…" while one exists, and Restart lives in the top-bar overflow now. */
    resume: ResumePoint?,
    /** What this viewer can watch of this title, as a pill — null when it has no prints. */
    includedPill: String?,
    /** Why this title cannot be played, in the viewer's words — null when it can. */
    deadEndReason: String? = null,
    /**
     * 2-button detail (Nov 2026): the two buttons, computed by the
     * ViewModel from the same state the tap decision reads — the label
     * is plain Play / Resume (the quality lives in the Video row
     * below, not baked into the button), the hint says why a greyed
     * button is greyed, and [onTryAgain] reloads the title from the
     * dead end. [playStarting] is the press-in-flight guard: while
     * true the Play button reads "Starting…" and a second tap is
     * ignored.
     */
    playLabel: String = "Play",
    playEnabled: Boolean = false,
    playStarting: Boolean = false,
    /**
     * DT-1 (Dec 2026): the determinate resolve progress
     * (0.20/0.55/0.85) — the Play button no longer renders a determinate
     * arc, it morphs into an indeterminate spinner reading "Finding the
     * best copy…". Retained for API compatibility (the ViewModel still
     * publishes it, tests + previews still pass it); the UI ignores it.
     */
    playProgress: Float? = null,
    /**
     * DT-1, retired by P0-8: the resolve stage's plain-words label
     * ("Finding the best copy…") — retired with the arc. Retained,
     * ignored, same as above.
     */
    playStage: String? = null,
    onPlayPrimary: () -> Unit = {},
    downloadLabel: String = "Download",
    downloadEnabled: Boolean = false,
    onDownloadPrimary: () -> Unit = {},
    /**
     * Spacious progress lane (7 Dec 2026): the active download for
     * this title, from the same ledger the Downloads screen reads —
     * null when nothing for this title is moving. The button morphs
     * on it, the inline row under the actions paints it, and the
     * sheet rungs read it by handle. [onPauseDownload] /
     * [onResumeDownload] are the row's in-place actions; a tap on the
     * row itself opens Downloads via [onOpenDownloads].
     */
    downloadProgress: DetailDownloadProgress? = null,
    onPauseDownload: () -> Unit = {},
    onResumeDownload: () -> Unit = {},
    onOpenDownloads: () -> Unit = {},
    playHint: String? = null,
    downloadHint: String? = null,
    onTryAgain: () -> Unit = {},
    /**
     * Audit Detail #1 (Nov 2026): the Video row's value — the picked
     * band, or what Auto reaches. Null when this title has no playable
     * qualities to choose from, so the row hides. [onOpenQualitySheet]
     * opens the quality sheet in browse mode (pick, don't play).
     */
    videoQualityText: String? = null,
    /**
     * DT-2 (Dec 2026): the season sub-page's entry point — the season
     * header's "See all" opens [SeasonScreen] for the selected
     * season. The inline dropdown + episode list stay the page's
     * own way to browse episodes.
     */
    onOpenSeason: (Int) -> Unit,
    /**
     * P1-8 (Nov 2026): the season the dropdown shows — [episodeRowSeason]
     * is the season the list shows (a dropdown pick changes it via
     * [onSelectEpisodeRowSeason]); [episodeProgress] is keyed by
     * (season, episode); [nextEpisode] marks the next unwatched one.
     * A season whose episodes live only in a pack shows its pack row
     * instead of an episode list.
     */
    episodeProgress: Map<Pair<Int, Int>, EpisodeProgress> = emptyMap(),
    episodeRowSeason: Int? = null,
    nextEpisode: Pair<Int, Int>? = null,
    onPlayEpisode: (Int, Int) -> Unit = { _, _ -> },
    onDownloadEpisode: (Int, Int) -> Unit = { _, _ -> },
    /**
     * Season quality switch (Dec 2026): the band one episode row
     * will play ("720p", or "Auto · 720p"), or null when it has no
     * playable copy — the row then shows "No copy". Null (the
     * default) means the caller provides no quality info at all, and
     * the row shows neither a chip nor "No copy" — so tests and
     * previews that pass nothing keep their existing screenshots.
     * The chip tap opens that episode's quality sheet;
     * [episodeHasDownload] veils the download icon when the episode
     * has no copy to save.
     */
    episodeQualityLabel: ((Int, Int) -> String?)? = null,
    onEpisodeQualityClick: (Int, Int) -> Unit = { _, _ -> },
    episodeHasDownload: (Int, Int) -> Boolean = { _, _ -> true },
    /**
     * P1-8 (Nov 2026): a whole-season file's own Play / Download —
     * the pack row's taps. A season with episodes never calls these;
     * a pack-only season never calls the episode taps above.
     */
    onPlayPack: (RankedPrint) -> Unit = {},
    onDownloadPack: (RankedPrint) -> Unit = {},
    onSelectEpisodeRowSeason: (Int) -> Unit = {},
    /**
     * P2 cast (Nov 2026): the cast row's photos, name → TMDb w185 photo
     * URL (from DetailUiState.castPhotos). A name mapped to null, or
     * absent, renders an initials circle. Defaults to empty — the
     * Paparazzi callers pass nothing and pin the initials state.
     */
    castPhotos: Map<String, String?> = emptyMap(),
    /** An actor in the cast row: open that actor's page. */
    onActorClick: (String) -> Unit = {},
    similarTitles: List<Post> = emptyList(),
    /**
     * P1-9 (Nov 2026): the similar rail loads after the page — while
     * it does, a fixed-height rail skeleton stands in its place
     * (below), so the page does not end in a bare gap that reads as
     * "no similar titles", and nothing below the fold reflows when
     * the titles land. True from the moment the detail paints (the
     * ViewModel raises it with the detail itself, before the fetch
     * starts — the flag is never false-then-true), false once the
     * rail answers, titles or none. A finished load with no titles
     * shows no rail at all, never a standing skeleton.
     */
    similarLoading: Boolean = false,
    /**
     * Diagnostics overhaul (2026-11-29): why the similar rail finished
     * empty — the short human cause from the failed /api/v1/related
     * call, or null when the rail loaded (titles or genuinely none).
     * DT-4 (Dec 2026): the cause is kept for diagnostics only and is
     * never rendered — it can carry a raw timing or HTTP code. A
     * failed rail shows plain words and a retry below; a genuinely
     * empty rail still shows nothing at all.
     */
    similarLoadCause: String? = null,
    /** Re-ask the similar rail after its load failed. */
    onRetrySimilar: () -> Unit = {},
    onPostClick: (Post) -> Unit = {},
    /**
     * A reload of a title that is already on screen. Null in the normal case. It arrives here
     * rather than through the full-screen error because the viewer can already read the
     * synopsis, the prints and the play button — what failed is the refresh underneath them,
     * and silently keeping a stale list looks exactly like a successful one.
     */
    reloadError: String?,
    onRetryReload: () -> Unit,
    /**
     * Spacious pass (Dec 2026): kept for API compatibility — the
     * actions themselves live in the top bar now (Save/Share corner
     * cluster, Report in the More overflow), so [DetailContent] no
     * longer reads these. Tests still pass them.
     */
    isFavorite: Boolean,
    onToggleFavorite: () -> Unit,
    /** REA #2: the "97% Match" for this title, or null when no row scored it. */
    matchPercent: Int? = null,
    onShare: () -> Unit,
    /** Open the broken-stream report — the top-bar More menu's Report action. */
    onReport: () -> Unit = {},
    /**
     * Spacious pass (Dec 2026): the top-bar More menu's Similar action —
     * a counter the top bar bumps once per tap; [DetailContent] scrolls
     * the "More Like This" rail into view whenever it rises above 0.
     * 0 is the never-asked state.
     */
    browseSimilarSignal: Int = 0,
    /** Open the Languages screen — the audio line's tap target. */
    onOpenLanguages: () -> Unit = {},
    contentPadding: PaddingValues,
    /**
     * P1-6 (Nov 2026): the quality selector — the playable bands, in
     * ladder order. Only the entitled bands are ever shown on this page
     * (in the "Video:" row's pick and the browse sheet it opens); a
     * locked band appears only as the one upgrade affordance. Empty
     * hides the selector entirely, so the detail goldens that pass
     * nothing keep rendering exactly as before.
     */
    qualityOptions: List<QualityOption> = emptyList(),
    /** P1-6: the bands among [qualityOptions] this viewer may not take — the top one names the upgrade affordance, never a chip. */
    lockedQualityBands: Set<String> = emptySet(),
    /** APP-02: the picked band, or null / "auto" for Auto. */
    selectedBand: String? = null,
    /** APP-02: the "Video:" row tapped — open the browse sheet. */
    onOpenQualitySheet: () -> Unit = {},
    /** P1-6: the upgrade affordance tapped — the ViewModel answers with the upsell line, same as a locked sheet row. */
    onLockedQualityBand: () -> Unit = {},
    /**
     * Round-6 motion (Nov 2026): the shared-element key + scopes for
     * the hero — the destination for the Library / Search / Home
     * posters. Null (the default) in tests and previews: the hero
     * then renders exactly as before, with no shared element.
     */
    sharedElementKey: String? = null,
    sharedTransitionScope: SharedTransitionScope? = null,
    animatedVisibilityScope: AnimatedVisibilityScope? = null,
) {
    val allPrints = (workPrints + seasons.flatMap { it.episodes.flatMap { e -> e.prints } } + seasons.flatMap { it.packedPrints })
    // The dead end's way out: the similar rail is the last item on the
    // page, and the requester is what scrolls it into view from the
    // actions above. Owned here, so the button and the rail agree.
    val similarBringIntoView = remember { BringIntoViewRequester() }
    // Spacious pass (Dec 2026): the top-bar More menu's Similar action
    // asks for this scroll by bumping [browseSimilarSignal]; the
    // requester itself stays owned here, so the button and the rail
    // still agree. 0 is never-asked — no scroll on first composition.
    LaunchedEffect(browseSimilarSignal) {
        if (browseSimilarSignal > 0) similarBringIntoView.bringIntoView()
    }
    // P2-12 (audit B-43): the sections' entered set — the My List pattern
    // (MyListScreen, round 6 §4), copied exactly: the set lives here,
    // above the LazyColumn, keyed on the section's fixed slot index, so a
    // section that scrolls out and back finds its index already in the
    // set and renders settled instead of replaying its stagger. The page
    // is one title's, so the set is session-scoped — a new title rebuilds
    // this content with a fresh set.
    var enteredSectionIndices by remember { mutableStateOf(setOf<Int>()) }
    // Spacious pass (Dec 2026): the Details block is collapsible now,
    // default EXPANDED — the genres, Languages row and Match %
    // disclosure hide behind one tap on the header when the viewer
    // wants them out of the way. Hoisted above the LazyColumn so the
    // choice survives scrolling the section out and back.
    var detailsExpanded by remember { mutableStateOf(true) }

    // Detail review (Nov 2026, P1): the hero bleeds full-width, so the
    // list itself carries no side padding — every item below pads itself
    // 16dp, and the hero item does not. The top stays 0 (edge-to-edge
    // under the transparent bar) and the bottom keeps the page's
    // breathing room, both from the caller's [detailContentPadding].
    val pageSides = Modifier.padding(horizontal = 16.dp)
    val listPadding = PaddingValues(
        start = 0.dp,
        top = contentPadding.calculateTopPadding(),
        end = 0.dp,
        bottom = contentPadding.calculateBottomPadding(),
    )
    LazyColumn(
        modifier = Modifier.fillMaxSize().testTag(DetailContentListTag),
        contentPadding = listPadding,
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        reloadError?.let { failure ->
            // InlineLoadFailure insets itself 16dp horizontally, so it
            // needs no pageSides of its own. Audit Detail #5: the stale
            // note says what survived — this banner only renders over
            // cached content, so "saved details" is always true here.
            // DT-5: the banner is a polite live region — a TalkBack
            // user hears the failed refresh, instead of silently
            // reading saved details as fresh ones.
            item(contentType = "reload-failure") {
                Box(
                    modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                ) {
                    InlineLoadFailure(
                        message = failure,
                        onRetry = onRetryReload,
                        staleNote = stringResource(R.string.detail_showing_saved),
                    )
                }
            }
        }

        item {
            DetailEntrance(
                index = 0,
                enteredIds = enteredSectionIndices,
                onEntered = { enteredSectionIndices = enteredSectionIndices + it },
            ) {
                DetailHeroSection(
                    post = post,
                    seasonCount = if (isSeries) seasons.size else 0,
                    includedPill = includedPill,
                    pageSides = pageSides,
                    matchPercent = matchPercent,
                    quality = videoQualityText,
                    sharedElementKey = sharedElementKey,
                    sharedTransitionScope = sharedTransitionScope,
                    animatedVisibilityScope = animatedVisibilityScope,
                )
            }
        }

        item {
            DetailEntrance(
                index = 1,
                enteredIds = enteredSectionIndices,
                onEntered = { enteredSectionIndices = enteredSectionIndices + it },
            ) {
                PrimaryActions(
                    modifier = pageSides,
                    // 2-button detail (Nov 2026): the label, the enabled
                    // state and the hints all come from the ViewModel — the
                    // same state the tap decision reads, so the button and
                    // the tap can never disagree about this title.
                    playLabel = playLabel,
                    playEnabled = playEnabled,
                    playStarting = playStarting,
                    // P0-8: the resolve state still arrives from the
                    // ViewModel (cleared on navigation or failure) — the
                    // button morphs on it now instead of painting the
                    // retired determinate arc + stage label.
                    playProgress = playProgress,
                    playStage = playStage,
                    onPlayPrimary = onPlayPrimary,
                downloadLabel = downloadLabel,
                downloadEnabled = downloadEnabled,
                downloadProgress = downloadProgress,
                onDownloadPrimary = onDownloadPrimary,
                playHint = playHint,
                downloadHint = downloadHint,
                onTryAgain = onTryAgain,
                deadEndReason = deadEndReason,
                )
            }
        }

        // Spacious progress lane (7 Dec 2026): the inline progress row
        // sits directly under the actions, as an in-flow list item —
        // quality + % + bytes + state + pause/resume, from the same
        // ledger the Downloads screen reads. It replaces the D1 banner
        // card in this seat: same dark card, richer state, and it stays
        // while the download moves instead of clearing 4 s after it
        // lands (a landed file is the button's own "✓ Downloaded").
        // A tap opens Downloads; the action button pauses / resumes in
        // place. Nothing renders when no download exists for the title.
        downloadProgress?.let { progress ->
            item {
                DetailDownloadProgressRow(
                    progress = progress,
                    modifier = pageSides,
                    onAction = {
                        when (detailDownloadActionFor(progress, hasLocalUri = false)) {
                            DetailDownloadAction.PAUSE -> onPauseDownload()
                            DetailDownloadAction.RESUME,
                            DetailDownloadAction.RETRY -> onResumeDownload()
                            DetailDownloadAction.PLAY_LOCAL,
                            DetailDownloadAction.NONE -> Unit
                        }
                    },
                    onOpenDownloads = onOpenDownloads,
                )
            }
        }

        // P1-6 (Nov 2026): the quality selector sits directly under
        // the actions — the "Video:" row names the pick, and Play /
        // Download act on it. The pre-play sheet is gone: quality is
        // chosen in the browse sheet the "Video:" row opens, never
        // before play, and the chip rail is gone with it — locked bands
        // never render as chips on this page, only as the one upgrade
        // affordance. The hero's included pill already states the tier.
        item {
            DetailEntrance(
                index = 2,
                enteredIds = enteredSectionIndices,
                onEntered = { enteredSectionIndices = enteredSectionIndices + it },
            ) {
                DetailQualitySelector(
                    modifier = pageSides,
                    qualityOptions = qualityOptions,
                    lockedBands = lockedQualityBands,
                    selectedBand = selectedBand,
                    onOpenQualitySheet = onOpenQualitySheet,
                    onLockedQualityBand = onLockedQualityBand,
                )
            }
        }

        // P0-9 (Nov 2026): the cam warning card is gone — "cam" is
        // camcorder-rip vocabulary no streamer ships to viewers. No
        // replacement card: the low-quality signal lives per print
        // (RankedPrint.isCam), not per quality band, so no chip on
        // this page can honestly carry a "Low quality source" badge —
        // a band mixes cam and clean prints. The card is dropped
        // entirely, per the audit's own fallback.

        // Detail redesign (Nov 2026): the story comes first — Netflix and
        // Disney+ both put the synopsis directly under the actions, and
        // ours buried it under a quality ladder and two upsell cards.
        // 2-button detail (Nov 2026): the ladder is gone from this page
        // as cards — quality is chosen in the Video row's browse sheet
        // above, never in a rung list — and the hero's included pill
        // already states the tier.
        // Frame-audit T4 (29 Nov 2026): the scraped description is
        // often a download-site blurb, not a synopsis — the SEO prefix
        // is stripped, and when no clean synopsis survives the
        // description is hidden instead of showing the spam.
        val synopsis = post.synopsis?.takeIf { it.isNotBlank() }
            ?.let { UserWords.cleanSynopsis(UserWords.stripSectionMarkers(it)) }
        if (synopsis != null) {
            item { Box(pageSides) { ExpandableSynopsis(text = synopsis) } }
        }

        // Spacious pass (Dec 2026): the utility row is gone — Save +
        // Share live in the top bar's corner cluster, Report + Similar
        // in its More overflow. Nothing it carried is lost, and the
        // page keeps no second copy of any of them.

        // P1-8 (Nov 2026): the languages line lived here — "Audio &
        // Subtitles", a name that matched neither its destination
        // (Languages) nor its place on the page. It lives in the
        // Details block now (after Cast), as a "Languages" row that
        // opens the same screen; the genres ride with it.

        // DT-1 (Dec 2026): the server caps the detail at 1,000
        // releases, and the "Show all versions (1,000+)" button that
        // used to sit here only re-fetched the same capped list —
        // getPostDetail takes no offset, so no next page exists to
        // load, and wiring one needs a new paged detail contract on
        // the server, not a client tap. The button is gone rather
        // than kept as a false promise. The cap stays the app's
        // problem, not the viewer's: the per-season episode counts
        // ARE corrected (B2) — the v2 `episode_guide` carries the
        // true total per season, and the season rows read it — and
        // the quality ladder already collapses every capped release
        // into one row per band, so no version the viewer can pick
        // is hidden behind the cap.
        // P1-8 (Nov 2026): one path to the episodes, Netflix shape — a
        // season dropdown + an inline episode list on this page. The
        // swipeable episode row is gone. The season sub-page is the
        // second path again (DT-2): the header below carries a
        // "See all" into it, for a 100+ episode season's tile grid
        // and batch download.
        // The per-season counts ARE corrected (B2): the v2
        // `episode_guide` carries the true total per season, and the
        // dropdown reads it — but the episodes behind it are still
        // only the capped releases. A season whose episodes live only
        // in a pack shows its pack row instead of a list; a mixed
        // season shows both. The episode rows are LazyColumn items
        // (not a nested list), so a 100+ episode season still recycles.
        if (isSeries) {
            // The ViewModel publishes the next unwatched season first,
            // then the resume season, then Season 1; until it does, the
            // first season stands in — a series never shows an empty
            // Seasons section waiting for a selection. Computed before
            // the header so its "See all" opens this season's sub-page.
            val selectedSeason =
                seasons.firstOrNull { it.number == episodeRowSeason } ?: seasons.firstOrNull()
            item(contentType = "seasons-header") {
                Box(pageSides) {
                    // Spacious pass (Dec 2026): the "Tick means
                    // watched…" legend rides as this header's subtitle
                    // now — one line, no extra LazyColumn item or gap
                    // of its own. The gaps note stays its own item
                    // below, only when holes exist.
                    SectionHeader(
                        title = "Seasons",
                        subtitle = stringResource(R.string.detail_episode_legend),
                        modifier = Modifier.padding(horizontal = 0.dp),
                        action = {
                            // DT-2: the season sub-page's entry point —
                            // the tile grid + batch episode download for
                            // the season on screen. Hidden when no season
                            // exists to open.
                            if (selectedSeason != null) {
                                SeeAllButton(
                                    onClick = { onOpenSeason(selectedSeason.number) },
                                    contentDescription = "See all Season ${selectedSeason.number} episodes",
                                )
                            }
                        },
                    )
                }
            }
            if (selectedSeason != null) {
                item(contentType = "season-dropdown") {
                    DetailEntrance(
                        index = 5,
                        enteredIds = enteredSectionIndices,
                        onEntered = { enteredSectionIndices = enteredSectionIndices + it },
                    ) {
                        Box(pageSides) {
                            SeasonDropdown(
                                seasons = seasons,
                                selectedSeason = selectedSeason.number,
                                onSelectSeason = onSelectEpisodeRowSeason,
                            )
                        }
                    }
                }
                selectedSeason.packedPrints.maxByOrNull { it.rankKey }?.let { packPrint ->
                    item(contentType = "season-pack") {
                        Box(pageSides) {
                            SeasonPackRow(
                                season = selectedSeason,
                                onPlay = { onPlayPack(packPrint) },
                                onKeep = { onDownloadPack(packPrint) },
                            )
                        }
                    }
                }
                if (selectedSeason.episodes.isNotEmpty()) {
                    // Screenshot pass 2, issue 8 (30 Nov 2026): name the
                    // holes instead of leaving the jump unexplained — the
                    // rows come from the prints' ranges, so an episode no
                    // version covers never becomes a row and the list jumps
                    // 1 → 4. The note only ever appears when the rendered
                    // numbers actually have a hole.
                    selectedSeason.missingEpisodesNote?.let { note ->
                        item(contentType = "episode-gaps") {
                            Box(pageSides) {
                                Text(
                                    text = note,
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                        }
                    }
                    items(
                        selectedSeason.episodes,
                        key = { "episode-${selectedSeason.number}-${it.numberWithinSeason}" },
                    ) { episode ->
                        Box(pageSides) {
                            // Season quality switch (Dec 2026): the chip
                            // shows the band this episode will play, or
                            // "No copy" when it has none — but only when
                            // the caller provides quality info at all
                            // (episodeQualityLabel null = no chip, so
                            // tests and previews keep their screenshots).
                            val label = episodeQualityLabel?.invoke(
                                selectedSeason.number,
                                episode.numberWithinSeason,
                            )
                            EpisodeListRow(
                                episode = episode,
                                isWatched = episodeProgress[selectedSeason.number to episode.numberWithinSeason]?.watched == true,
                                isNext = nextEpisode == (selectedSeason.number to episode.numberWithinSeason),
                                onPlay = { onPlayEpisode(selectedSeason.number, episode.numberWithinSeason) },
                                onDownload = { onDownloadEpisode(selectedSeason.number, episode.numberWithinSeason) },
                                posterUrl = post.posterUrl,
                                qualityLabel = if (episodeQualityLabel == null) null else (label ?: "No copy"),
                                onQualityClick = label?.let {
                                    { onEpisodeQualityClick(selectedSeason.number, episode.numberWithinSeason) }
                                },
                                downloadEnabled = episodeHasDownload(
                                    selectedSeason.number,
                                    episode.numberWithinSeason,
                                ),
                            )
                        }
                    }
                }
            }
        }

        // Cast, from the catalog's own scraped list — only what the server
        // actually stored, parsed into names (see parseCastNames). A title
        // with no cast data shows no section at all: no fake names, no
        // empty "Cast" header. A tap opens the Actor screen.
        val cast = parseCastNames(post.castNames)
        if (cast.isNotEmpty()) {
            item {
                DetailEntrance(
                    index = 6,
                    enteredIds = enteredSectionIndices,
                    onEntered = { enteredSectionIndices = enteredSectionIndices + it },
                ) {
                    Box(pageSides) { CastRow(cast = cast, photos = castPhotos, onActorClick = onActorClick) }
                }
            }
        }

        // P1-8 (Nov 2026): the Details block — genres, languages, and
        // the Match % disclosure, in one place, after Cast. The genre
        // chips left the hero (chips on a backdrop read as a filter
        // affordance); the languages line left its standalone slot
        // (its name matched neither its destination, Languages, nor
        // its place on the page). Nothing here reorders the page: the
        // block sits between Cast and More Like This, and renders
        // nothing at all when the title carries none of the three.
        // The work's own languages are a plain val, not remember: this
        // runs in the LazyColumn's scope, which is not a @Composable
        // context, and the list is one short parse.
        val originalLanguages =
            WireText.listOf(post.language).map { it.trim() }.filter(::isKnownLanguage)
        val detailsAudioLine = audioSubtitleLine(allPrints, originalLanguages)
        if (post.genreList.isNotEmpty() ||
            detailsAudioLine != null || matchPercent != null
        ) {
            item(contentType = "details") {
                // P1-8 fixup: the header stays outside the entrance —
                // it is the anchor the tests swipe to, so it is always
                // in the semantics tree and placed (the P1-9 rail does
                // the same; DetailEntrance hid the header until its
                // delay elapsed, Android 45538692963, and the
                // genresLiveInTheDetailsBlockNotTheHero test caught the
                // same shape here in Android 45810913696). Only the
                // rows ride the entrance now; the gaps are unchanged
                // (12dp between header and rows, as inside the block).
                Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Box(pageSides) {
                        // Spacious pass (Dec 2026): the Details header
                        // is the collapse toggle — one tap hides the
                        // whole block, default expanded. The chevron
                        // points up while open, down while closed. The
                        // Match % disclosure inside stays collapsed by
                        // default, as before.
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .heightIn(min = 48.dp)
                                .clickable(
                                    onClick = { detailsExpanded = !detailsExpanded },
                                    role = Role.Button,
                                )
                                .semantics {
                                    contentDescription = if (detailsExpanded) {
                                        "Details, expanded"
                                    } else {
                                        "Details, collapsed"
                                    }
                                },
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            SectionHeader(
                                title = "Details",
                                modifier = Modifier.weight(1f).padding(horizontal = 0.dp),
                            )
                            Icon(
                                painterResource(
                                    if (detailsExpanded) R.drawable.ic_action_keyboard_arrow_up
                                    else R.drawable.ic_action_keyboard_arrow_down,
                                ),
                                contentDescription = null,
                                modifier = Modifier.size(20.dp),
                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                    AnimatedVisibility(visible = detailsExpanded) {
                        DetailEntrance(
                            index = 7,
                            enteredIds = enteredSectionIndices,
                            onEntered = { enteredSectionIndices = enteredSectionIndices + it },
                        ) {
                            Box(pageSides) {
                                DetailsSection(
                                    genres = post.genreList,
                                    audioLine = detailsAudioLine,
                                    matchPercent = matchPercent,
                                    onOpenLanguages = onOpenLanguages,
                                )
                            }
                        }
                    }
                }
            }
        }

        // P1-9 (Nov 2026): the similar rail's reserved height. While the
        // rail loads, a fixed-height skeleton stands in its place — the
        // real header (a section name, not data) over PosterRailSkeleton,
        // the same shape the real rail fills in with, so nothing below
        // the fold reflows when the titles land. The skeleton is the
        // rail's own height: the header plus one rail of poster cells,
        // the same geometry the loaded rail paints. Only while the rail
        // is empty AND still loading: a finished load with no titles
        // shows no rail at all, never a standing skeleton.
        if (similarLoading && similarTitles.isEmpty()) {
            item(contentType = "similar-loading") {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    SectionHeader(title = "More Like This", modifier = pageSides)
                    PosterRailSkeleton()
                }
            }
        }

        // Diagnostics overhaul (2026-11-29): a finished rail load that
        // failed says so instead of silently showing no rail — the
        // /api/v1/related failure the retest caught (no response in
        // 8579ms) used to vanish here. A genuinely empty page still
        // shows nothing: only a failure gets the line and the retry.
        // DT-4 (Dec 2026): the line is plain words only — the cause
        // stays in state for diagnostics, never on screen: apiFailureCause
        // can carry a raw timing ("slow — took 8579ms"), an HTTP code
        // ("(HTTP 404)") or an exception class name, and none of those
        // is anything the viewer can act on. The retry below is the
        // action; the sentence is the news.
        if (!similarLoading && similarTitles.isEmpty() && similarLoadCause != null) {
            item(contentType = "similar-failed") {
                Column(
                    modifier = pageSides,
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    SectionHeader(title = "More Like This")
                    Text(
                        text = "Similar titles couldn't load.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    TextButton(
                        onClick = onRetrySimilar,
                        modifier = Modifier.heightIn(min = 48.dp),
                    ) {
                        Text(stringResource(R.string.detail_try_again))
                    }
                }
            }
        }

        if (similarTitles.isNotEmpty()) {
            item(contentType = "similar-titles") {
                // P1-9 (Nov 2026): the rail staggers in — the My List
                // entered-ids pattern, one card at a time (index × 40ms,
                // capped at 400ms), settled in inspection mode so a
                // golden pins the finished rail. The header stays
                // outside the animation: it is the anchor the dead end
                // scrolls to and the tests swipe to, so it is always in
                // the semantics tree. Two earlier entrances failed here
                // and are NOT revived: DetailEntrance hid the header
                // until its delay elapsed (Android 45538692963), and a
                // graphicsLayer spring was captured mid-flight by
                // Paparazzi, vanishing the rail from all 7 Detail
                // goldens (records 199 + 205).
                val inPreview = LocalInspectionMode.current
                var similarEnteredIds by remember { mutableStateOf(setOf<Int>()) }
                Column(
                    modifier = Modifier
                        .bringIntoViewRequester(similarBringIntoView)
                        .then(pageSides),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    SectionHeader(title = "More Like This")
                    MediaRail(
                        items = similarTitles,
                        key = { it.id },
                        contentPadding = PaddingValues(0.dp),
                    ) { similar ->
                        val index = similarTitles.indexOf(similar)
                        val isEntered = similar.id in similarEnteredIds
                        LaunchedEffect(Unit) {
                            if (inPreview) return@LaunchedEffect
                            if (similar.id in similarEnteredIds) return@LaunchedEffect
                            delay(minOf(index * 40, 400).toLong())
                            similarEnteredIds = similarEnteredIds + similar.id
                        }
                        AnimatedVisibility(
                            visible = isEntered || inPreview,
                            enter = fadeIn(
                                animationSpec = MaterialTheme.motionScheme.defaultEffectsSpec(),
                            ) + scaleIn(
                                animationSpec = MaterialTheme.motionScheme.defaultSpatialSpec(),
                                initialScale = 0.96f,
                            ),
                        ) {
                            PosterCard(
                                post = similar,
                                onClick = { onPostClick(similar) },
                            )
                        }
                    }
                }
            }
        }
    }
}

/**
 * Round-6 motion (Nov 2026): the hero's shared-element modifier —
 * the destination half of the "poster-<workId>" transition. It is
 * [Modifier] (a no-op) whenever the key or either scope is missing,
 * so the hero renders exactly as before until the infra's
 * SharedTransitionLayout hands the screen its scopes. Both
 * rememberSharedContentState and sharedElement are members of the
 * SharedTransitionScope (not top-level imports) — the state is
 * created on the scope, and sharedElement takes it as
 * sharedContentState. The remember call lives inside the guard, so
 * no shared-content state is created while the transition is dormant.
 */
@Composable
private fun heroSharedElementModifier(
    key: String?,
    sharedTransitionScope: SharedTransitionScope?,
    animatedVisibilityScope: AnimatedVisibilityScope?,
): Modifier {
    if (key == null || sharedTransitionScope == null || animatedVisibilityScope == null) {
        return Modifier
    }
    return with(sharedTransitionScope) {
        Modifier.sharedElement(
            sharedContentState = rememberSharedContentState(key = key),
            animatedVisibilityScope = animatedVisibilityScope,
        )
    }
}

@Composable
private fun DetailHeroSection(
    post: PostDetail,
    seasonCount: Int,
    includedPill: String?,
    /** The page's side padding — the fallback pads itself with it; the bleed does not. */
    pageSides: Modifier,
    /** REA #2: the "97% Match" for this title, or null when no row scored it. */
    matchPercent: Int? = null,
    /** S2 (round 2): the picked quality band for the meta line, null when the title has no quality options. */
    quality: String? = null,
    /** Round-6 motion: the shared-element key + scopes for the hero image. Null until the infra lands. */
    sharedElementKey: String? = null,
    sharedTransitionScope: SharedTransitionScope? = null,
    animatedVisibilityScope: AnimatedVisibilityScope? = null,
) {
    val heroSharedElement = heroSharedElementModifier(
        key = sharedElementKey,
        sharedTransitionScope = sharedTransitionScope,
        animatedVisibilityScope = animatedVisibilityScope,
    )
    val backdropUrl = remember(post.backdropList) {
        post.backdropList.firstOrNull { it.isNotBlank() }
    }
    if (backdropUrl == null) {
        // Detail review (Nov 2026, P1): the no-backdrop fallback is
        // kept — the poster + title block, padded like any other item.
        // Screenshot-fix D1 (2026-11-16): this branch starts at y=0
        // (detailContentPadding top is 0 for the full-bleed hero), so
        // the poster + title slid under the status bar and the title
        // collided with the clock and signal icons (Resident Evil,
        // The Paradise). The fallback has no artwork to bleed, so it
        // starts below the status bar AND the floating top bar (64dp).
        Box(pageSides.statusBarsPadding().padding(top = 64.dp)) {
            PosterHeader(
                post = post,
                seasonCount = seasonCount,
                includedPill = includedPill,
                matchPercent = matchPercent,
                quality = quality,
                sharedElementKey = sharedElementKey,
                sharedTransitionScope = sharedTransitionScope,
                animatedVisibilityScope = animatedVisibilityScope,
            )
        }
        return
    }
    // Detail review (Nov 2026, P1): the hero bleeds full-width — a 16:9
    // backdrop with no radius, a stronger bottom scrim, and the title
    // block over the scrim. The floating mini-poster is gone: the
    // backdrop IS the artwork now.
    // Screenshot-fix D1 (2026-11-16): the title block is five rows tall
    // (title + meta + pill + rating + genres) and bottom-aligned in a
    // 16:9 hero, so on a narrow phone its top reached into the floating
    // top bar and the title ran under the back arrow (Kraven the
    // Hunter). The hero keeps a minimum height of 272dp — status bar +
    // top bar (88dp) + a two-line title block (188dp) + bottom padding
    // (12dp) + a margin — so the block's top can never enter the bar's
    // zone, whatever the backdrop's aspect gives. The backdrop still
    // bleeds edge-to-edge at the top; only the box below it grows.
    // Spacious pass (Dec 2026): 272dp, down from 296dp — the title
    // block lost a row (the ★ rating folded into the meta line) and
    // its bottom padding is 12dp, so the hero keeps the same clearance
    // with less height.
    // Screenshot pass 3 (30 Nov 2026): the hero reads as a black void
    // with a spinner while the backdrop loads — not because the load
    // fails, but because the scrim below paints OVER the loading slot
    // (WelcomePoster + shimmer), darkening it to near-black, and the
    // 30 s loading deadline lets it sit there. Two changes: the scrim
    // is gated on the backdrop actually having landed (onBitmap — only
    // a real success fires it), so while loading the branded slot
    // shows through a lighter scrim; and the hero's loading deadline
    // is 8 s, so a stalled backdrop falls back to the Hero-tone
    // branded surface instead of spinning. The failed-backdrop tone
    // is Hero now (it was the Tile default — the comment in
    // CatalogImage already promised the hero gradient).
    var backdropLoaded by remember(backdropUrl) { mutableStateOf(false) }
    Box(modifier = Modifier.fillMaxWidth().heightIn(min = 272.dp)) {
        // MM UI/UX top-10 #9: the ambient backdrop — the same art, blurred
        // and darkened, filling the hero box behind the sharp 16:9 image.
        // The reference is blur(40px) brightness(0.35) saturate(1.4) under
        // a gradient to the page bg; here the blur is 24dp on the same
        // cached image (Coil serves it from memory, no second fetch) at
        // 1.15x so its softened edges never show, under a black 65% veil.
        // On a narrow phone the hero box (272dp min) is taller than the
        // 16:9 image, so the ambient band shows behind the title block —
        // the cinema-lobby read. On a wide screen the sharp image fills
        // the box and the ambient hides, exactly as before. Below API 31
        // `blur` is a no-op and the veil + scrim still carry the depth.
        CatalogImage(
            url = backdropUrl,
            contentDescription = null,
            modifier = Modifier
                .fillMaxSize()
                .blur(24.dp)
                .graphicsLayer {
                    scaleX = 1.15f
                    scaleY = 1.15f
                },
            contentScale = ContentScale.Crop,
            surface = ImageSurface.Hero,
            fallbackLabel = null,
            fallbackTone = FallbackTone.Hero,
            loadingDeadlineMs = 8_000L,
        )
        Box(
            modifier = Modifier
                .fillMaxSize()
                .background(Color.Black.copy(alpha = 0.65f)),
        )
        // UI-2027 lane 2: a jade-tinted gradient over the ambient blur —
        // the hero reads as brand while the backdrop loads, not a black
        // void; low opacity, fading to transparent before the title.
        Box(
            modifier = Modifier
                .fillMaxSize()
                .background(
                    Brush.verticalGradient(
                        listOf(
                            MaterialTheme.colorScheme.primary.copy(alpha = 0.12f),
                            Color.Transparent,
                        ),
                    ),
                ),
        )
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .aspectRatio(CardGeometry.WIDE_ART_ASPECT),
        ) {
            CatalogImage(
                url = backdropUrl,
                contentDescription = null,
                // Round-6 motion: the hero backdrop is the shared
                // element's destination — the source poster morphs
                // into this frame. A no-op until the infra lands.
                modifier = Modifier.fillMaxSize().then(heroSharedElement),
                contentScale = ContentScale.Crop,
                // Speed audit S-7 (Dec 2026): the detail hero is a
                // full-width 16:9 backdrop — 1080x608, never a square.
                surface = ImageSurface.Hero,
                // Video-audit #32 class (Nov 2026, same fix as
                // SearchResultRow): no monogram on a failed backdrop
                // load — the title block over the scrim already
                // carries the title, so the fallback paints the mark
                // only, never the title twice.
                fallbackLabel = null,
                fallbackTone = FallbackTone.Hero,
                loadingDeadlineMs = 8_000L,
                onBitmap = { backdropLoaded = true },
            )
            // The scrim is the title block's contrast, not a lid on the
            // loading slot: full strength over a landed backdrop, half
            // strength while it loads, so the branded loading slot reads
            // as brand instead of a black void.
            val scrimScale = if (backdropLoaded) 1f else 0.55f
            Box(
                modifier = Modifier
                    .fillMaxSize()
                    .background(
                        Brush.verticalGradient(
                            0f to Color.Transparent,
                            0.45f to MaterialTheme.colorScheme.background.copy(alpha = 0.35f * scrimScale),
                            0.75f to MaterialTheme.colorScheme.background.copy(alpha = 0.75f * scrimScale),
                            1f to MaterialTheme.colorScheme.background.copy(alpha = 1f * scrimScale),
                        ),
                    ),
            )
        }
        // UI-2027 lane 2: the top scrim — a black gradient from the top
        // edge, so the floating back / save / share / dislike bar stays
        // readable over any artwork, bright or dark.
        Box(
            modifier = Modifier
                .align(Alignment.TopCenter)
                .fillMaxWidth()
                .height(120.dp)
                .background(
                    Brush.verticalGradient(
                        listOf(
                            Color.Black.copy(alpha = 0.45f),
                            Color.Transparent,
                        ),
                    ),
                ),
        )
        DetailTitleBlock(
            post = post,
            seasonCount = seasonCount,
            includedPill = includedPill,
            matchPercent = matchPercent,
            quality = quality,
            // D1: the hero title caps at two lines — a three-line title
            // is what pushed the block into the top bar. The full title
            // stays in the block's semantics and on the no-backdrop
            // header, which keeps three lines.
            titleMaxLines = 2,
            modifier = Modifier
                .align(Alignment.BottomStart)
                .then(pageSides)
                .padding(bottom = 12.dp),
        )
    }
}

/**
 * P1-8 (Nov 2026): the hero's meta line, built once and shared by the
 * full-bleed overlay and the no-backdrop poster header — the two must
 * never drift apart. Pure so the meta rules are testable without a
 * device. A series is "Series · N Seasons": no runtime (a series has
 * no single runtime) and no resolution (resolution belongs in the
 * quality row only — the old line duplicated the QualitySelector two
 * modules down). A movie keeps its runtime. [quality] is retained
 * for API compatibility (callers still pass it) and ignored: the
 * picked band lives in the Video row, never in this line.
 */
internal fun detailMetaParts(post: PostDetail, seasonCount: Int, matchPercent: Int? = null, quality: String? = null): List<String> =
    listOfNotNull(
        // REA #2 (Netflix, Nov 2026): the Match % leads the line — "97%
        // Match · 2023 · Series" — and only when a row scored this title.
        // Null means no score: the line is exactly as before. What the
        // % means lives in the Details block ("How we compute Match %").
        matchPercent?.let { "$it% Match" },
        // Spacious pass (Dec 2026): the ★ rating folds into this line —
        // "★7.4 · 2026 · 1h 42m" — so the title block keeps one row
        // instead of two and the pill stands alone below it. No rating
        // recorded means no star, never "★ 0.0".
        UserWords.displayRating(post.imdbRating)?.let { "★$it" },
        // M3 (home review, Nov 2026): the year comes from [Post.yearLabel],
        // the guarded choke point — the old inline `takeIf { it > 0 }`
        // let an impossible year straight onto the header.
        post.yearLabel,
        // Detail review (Nov 2026, P1): "Movie" adds nothing — the page
        // IS a movie. Any other type word stays: a series is named by
        // its type here and counted by its seasons below.
        post.typeLabel?.takeIf { it != "Movie" },
        // P1-8: a runtime next to a season count is wrong — a series
        // has no single runtime — so only a movie (no seasons) paints
        // one. Language is NOT in this line: it lives in the Details
        // block's Languages row, where a viewer goes to change it.
        if (seasonCount == 0) formatRuntimeMinutes(post.runtimeMinutes) else null,
        if (seasonCount > 0) "$seasonCount ${if (seasonCount == 1) "season" else "seasons"}" else null,
    )

/**
 * Detail review (Nov 2026, P1): the title + meta + included pill +
 * rating + genre chips, shared by the full-bleed hero overlay and the
 * no-backdrop poster header — one block, two placements, so a fix to
 * the meta or the chips lands in both.
 */
@Composable
private fun DetailTitleBlock(
    post: PostDetail,
    seasonCount: Int,
    includedPill: String?,
    modifier: Modifier = Modifier,
    /** Screenshot-fix D1 (2026-11-16): the hero caps at two lines — see [DetailHeroSection]. */
    titleMaxLines: Int = 3,
    /** REA #2: the "97% Match" for this title, or null when no row scored it. */
    matchPercent: Int? = null,
    /** S2 (round 2): the picked quality band for the meta line ("1080p" / "Auto · up to 4K"), null when the title has no quality options. */
    quality: String? = null,
) {
    Column(modifier = modifier, verticalArrangement = Arrangement.spacedBy(4.dp)) {
        // Robo run 3: this title text is identical to the bar title above
        // it, so the big title carries its own spoken name.
        // Detail redesign (Nov 2026): the painted title is the cleaned
        // one — the server's display title when it sent one, else the
        // clean title with its year/language/type suffix stripped, so
        // "No Hard Feelings (2023) English Movie" paints as
        // "No Hard Feelings" above a meta line that already states them.
        val titleText = detailDisplayTitle(post)
        // Audit Q11 (Dec 2026): a long hero title shrinks 1–2 steps when it
        // does not fit the 2-line cap, so it keeps its ending ("…Castle of
        // the Undersea Devil") instead of truncating to "…". The floor is two
        // 0.85 steps below the design size, so the shrink can move at most
        // twice; the ellipsis stays as the last resort below it. The house
        // pattern (NavGraph's bottom-nav label): a guarded state change that
        // can only move one way, so it can never loop — and the state is
        // keyed on the title, the line cap and the font scale, so a new title
        // or a font-scale change restores the design size instead of keeping
        // a stale shrink.
        val titleStyle = MaterialTheme.typography.headlineMedium
        val titleMinFontSize = titleStyle.fontSize * 0.85f * 0.85f
        val fontScale = LocalDensity.current.fontScale
        var titleFontSize by remember(titleText, titleMaxLines, fontScale) {
            mutableStateOf(titleStyle.fontSize)
        }
        Text(
            text = UserWords.breakableTitle(titleText),
            style = titleStyle,
            fontSize = titleFontSize,
            fontWeight = FontWeight.Bold,
            color = MaterialTheme.colorScheme.onBackground,
            maxLines = titleMaxLines,
            overflow = TextOverflow.Ellipsis,
            onTextLayout = { result ->
                if (result.hasVisualOverflow && titleFontSize > titleMinFontSize) {
                    val shrunk = titleFontSize * 0.85f
                    titleFontSize = if (shrunk < titleMinFontSize) titleMinFontSize else shrunk
                }
            },
            modifier = Modifier.semantics { contentDescription = "Title: $titleText" },
        )
        val meta = detailMetaParts(post, seasonCount, matchPercent, quality)
        if (meta.isNotEmpty()) {
            Text(meta.joinToString(" · "), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        // Spacious pass (Dec 2026): the VIP/Free pill stands alone on
        // this row now — the ★ rating folded into the meta line above,
        // so there is no second badge beside it. The row only renders
        // when a pill exists at all.
        includedPill?.let { pill ->
            // Detail review (Nov 2026, P1): the included line is a pill
            // now, not a sentence. VIP draws the eye in the rung pill's
            // own colours (primaryContainer); a free viewer reads the
            // cap. The ViewModel is the only producer — it emits "VIP"
            // or "Free · up to X" — so the VIP check is an exact match
            // on its own word.
            Pill(
                text = pill,
                backgroundColor = if (pill == "VIP") {
                    MaterialTheme.colorScheme.primaryContainer
                } else {
                    MaterialTheme.colorScheme.surfaceVariant
                },
                contentColor = if (pill == "VIP") {
                    MaterialTheme.colorScheme.onPrimaryContainer
                } else {
                    MaterialTheme.colorScheme.onSurfaceVariant
                },
            )
        }
        // P1-8 (Nov 2026): the genre chips are gone from the hero —
        // chips on a backdrop read as a filter affordance, and the
        // hero already says what the title is. Genres live in the
        // Details block now, with the Languages row.
    }
}

// P1-8 (Nov 2026): GenreChipsRow is gone with the hero chips —
// genres live in the Details block now, as wrapping chips with no
// scroll and no fade. Its 22dp fade tag goes with it.
@Composable
private fun PosterHeader(
    post: PostDetail,
    /** Seasons, for a series — 0 for a movie, which has none to count. */
    seasonCount: Int = 0,
    /** What this viewer can watch of this title, as a pill — null when it has no prints. */
    includedPill: String? = null,
    /** REA #2: the "97% Match" for this title, or null when no row scored it. */
    matchPercent: Int? = null,
    /** S2 (round 2): the picked quality band for the meta line, null when the title has no quality options. */
    quality: String? = null,
    /** Round-6 motion: the shared-element key + scopes for the poster. Null until the infra lands. */
    sharedElementKey: String? = null,
    sharedTransitionScope: SharedTransitionScope? = null,
    animatedVisibilityScope: AnimatedVisibilityScope? = null,
) {
    Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        // The poster's own colour, sampled once it loads: a 1dp border in the
        // artwork accent frames the poster in its own palette. No bitmap yet
        // (still loading, gated, or failed) means no accent sample — but the
        // frame is still there, in the neutral outlineVariant, so the poster
        // always reads as a defined card against the dark background instead
        // of a flat rectangle that blends into it (Robo run 6: the unloaded
        // poster's image contrast, 1.33). A neutral frame is not a fake
        // accent sample: it claims no colour from the artwork.
        var posterBitmap by remember(post.id) { mutableStateOf<android.graphics.Bitmap?>(null) }
        // Frame-audit H2 (29 Nov 2026): white-background logo art never
        // renders as a poster — sampled on arrival, falls back to the
        // dark branded placeholder instead of a blank white tile.
        var whiteLogoArt by remember(post.id) { mutableStateOf(false) }
        val posterAccent = rememberArtworkAccent(posterBitmap)
        // Round-6 motion: the no-backdrop poster's shared element —
        // the same key as the backdrop, so whichever hero image is
        // shown is the transition's destination. A no-op until the
        // infra lands.
        val posterSharedElement = heroSharedElementModifier(
            key = sharedElementKey,
            sharedTransitionScope = sharedTransitionScope,
            animatedVisibilityScope = animatedVisibilityScope,
        )
        Box(
            modifier = Modifier
                .width(CardGeometry.DETAIL_POSTER_WIDTH_DP.dp)
                .aspectRatio(CardGeometry.POSTER_ASPECT)
                .clip(RoundedCornerShape(16.dp))
                .background(MaterialTheme.colorScheme.surfaceVariant)
                .border(
                    width = 1.dp,
                    color = if (posterBitmap != null) posterAccent.copy(alpha = 0.6f) else MaterialTheme.colorScheme.outlineVariant,
                    shape = RoundedCornerShape(16.dp),
                )
                .then(posterSharedElement),
            contentAlignment = Alignment.Center,
        ) {
            if (!post.posterUrl.isNullOrBlank() && !whiteLogoArt) {
                CatalogImage(
                    url = post.posterUrl,
                    contentDescription = "${detailDisplayTitle(post)} poster",
                    modifier = Modifier.fillMaxSize(),
                    // Speed audit S-7 (Dec 2026): the detail header poster
                    // is the screen's focal poster — 720 px wide.
                    surface = ImageSurface.DetailPoster,
                    // Video-audit #32 class (Nov 2026, same fix as
                    // SearchResultRow): no monogram — the title block
                    // beside the poster already carries the title, so
                    // the fallback paints the mark only.
                    // Video audit issue 27 reconciled with frame-audit
                    // H1: a backdrop filed as this poster fits over its
                    // blurred fill, never centre-cropped to a fragment.
                    slotAspect = CardGeometry.POSTER_ASPECT,
                    fitWideArt = true,
                    fallbackLabel = null,
                    onBitmap = { bitmap ->
                        posterBitmap = bitmap
                        whiteLogoArt = bitmap?.let(::isWhiteLogoArt) ?: false
                    },
                    // Frame-audit H1 (29 Nov 2026): a backdrop filed
                    // as a poster centre-crops to fill this 2:3 slot —
                    // the old fitted strip read as a broken 16:9 strip.

                    // S5: the loading slot paints in the poster's own
                    // accent, like the rail tiles — the accent is already
                    // sampled here for the border. Revyl 3395 (f6): only
                    // once a bitmap has actually landed. Before that the
                    // accent is just the brand floor, and passing the floor
                    // as the tint paints a bare flat block with no mark
                    // whenever the fetch stalls — the same blank-green
                    // tile the rails showed. No bitmap yet means no tint:
                    // the slot shows the branded mark instead, the same
                    // no-bitmap-no-accent rule the border above follows.
                    accentTint = if (posterBitmap != null) posterAccent else null,
                )
            } else {
                ImageFallbackCard(
                    modifier = Modifier.fillMaxSize(),
                    // Video-audit #32 class (Nov 2026, same fix as
                    // SearchResultRow): no monogram — the title block
                    // beside the poster already carries the title, so
                    // the fallback paints the mark only.
                    label = null,
                )
            }
        }

        // Detail review (Nov 2026, P1): the title block is shared with
        // the full-bleed hero overlay — one block, two placements.
        DetailTitleBlock(
            post = post,
            seasonCount = seasonCount,
            includedPill = includedPill,
            matchPercent = matchPercent,
            quality = quality,
            modifier = Modifier.weight(1f),
        )
    }
}

/**
 * Detail review (Nov 2026, P1): one 40dp translucent circular target
 * for the transparent top bar — the same scrim-circle pattern the
 * season header's download button uses, so the back and More icons
 * read over any hero artwork.
 */
@Composable
private fun DetailTopBarTarget(
    onClick: () -> Unit,
    content: @Composable () -> Unit,
) {
    // Detail review (Nov 2026, P1): the 48dp touch-target floor — the
    // back and More targets were 40dp circles. The floating bar over
    // the hero has room for the full floor, so there is no exception
    // to record here.
    // MM UI/UX top-10 #4 (Dec 2026): the glass circle — a 44dp disc in
    // white 10% with a 1dp white 12% rim, the reference site's glass
    // action button, inside the 48dp touch target (the Pick 3 pattern:
    // the disc reads smaller than the target it sits in). The old
    // scrim-60% disc is gone: glass reads as glass over artwork, scrim
    // reads as a hole. Back, More, Save, Follow and Share all ride this
    // one target, so the bar stays one treatment.
    Box(
        modifier = Modifier.size(48.dp),
        contentAlignment = Alignment.Center,
    ) {
        Box(
            modifier = Modifier
                .size(44.dp)
                .clip(CircleShape)
                .background(Color.White.copy(alpha = 0.10f))
                .border(1.dp, Color.White.copy(alpha = 0.12f), CircleShape),
            contentAlignment = Alignment.Center,
        ) {
            IconButton(onClick = onClick, modifier = Modifier.size(48.dp)) {
                content()
            }
        }
    }
}

/**
 * Detail redesign (Nov 2026): the Cast button, on this page instead of in
 * the player. The same standard route-picker the player used — a
 * `MediaRouteButton` is a View, not a composable, and the framework owns
 * the picker dialog plus the button's own connected / connecting states
 * ([CastButtonFactory.setUpMediaRouteButton]). It rides the same 48dp
 * translucent circle as back and More, so it reads over any artwork; the
 * button is composed only when a receiver is actually there (the
 * ViewModel's `castAvailable`), so the bar stays clean for everyone else.
 * No prose of its own: the description comes from `detail_cast`.
 */
@Composable
private fun DetailCastButton() {
    val description = stringResource(R.string.detail_cast)
    // MM top-10 #4: the same glass circle as [DetailTopBarTarget] — Cast
    // rides its own disc (a MediaRouteButton is a View, so it cannot sit
    // inside that target), and the two must never drift apart.
    Box(
        modifier = Modifier.size(48.dp),
        contentAlignment = Alignment.Center,
    ) {
        Box(
            modifier = Modifier
                .size(44.dp)
                .clip(CircleShape)
                .background(Color.White.copy(alpha = 0.10f))
                .border(1.dp, Color.White.copy(alpha = 0.12f), CircleShape),
            contentAlignment = Alignment.Center,
        ) {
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
    }
}

/**
 * P2 (Nov 2026): the hero Download pill's spoken name is the full cost
 * label ("Download · 720p · 1.3 GB") while its visible verb is the short
 * "Download" — so tests scope to it by tag instead of by what it says.
 * The utility row's Download mirror is gone (Dec 2026): one Download
 * action on the page, the pill.
 */
internal const val PrimaryDownloadPillTag = "primary-download-pill"

/**
 * Test tag for [DetailContent]'s LazyColumn. P1-8 resume (Nov 2026):
 * the genres test used to scroll by index on onRoot() — but the root
 * is a 320×470 wrapper with 1 child, not the list, so
 * performScrollToIndex could never reach the Details item (Android
 * 45810913696, 45814176899, 45822497145: "Failed to scroll to index 6,
 * the node is missing"). The repo's own deterministic pattern
 * (PickThreeVisitTest, SearchPagingTest, LiveTvMockupTest) scrolls the
 * list itself by tag, so the tag lives here.
 */
internal const val DetailContentListTag = "detailContentList"

/**
 * P0-8 (Nov 2026): exactly ONE primary CTA. Play takes the wider share
 * of the row (filled jade) and Download sits beside it as a tonal pill
 * (Disney+ shape) — the old two stacked full-width buttons made
 * two "primaries" and pushed the synopsis below the fold. Play morphs
 * while it resolves: Play → indeterminate spinner reading "Finding
 * the best stream…" → playback (Netflix-style). The fake determinate
 * arc (0.20/0.55/0.85 stages) and its stage-label row are gone — the
 * numbers were stages, not progress — and there is no separate label
 * row: the label lives inside the morphing button. The helper hints
 * under the buttons are gone too; only the reason a greyed button is
 * greyed still shows, as one line under that button (the dead-end
 * reason under Play is the F-12 handling, kept). The quality choice
 * lives in the selector above, never here — both buttons act on the
 * picked band. A dead end greys Play, says why in plain words, and
 * offers [Try again] — the viewer is never left at a wall with no way
 * out. Play reads "Resume…" while a resume exists; Restart lives in
 * the top-bar overflow. The name stays `PrimaryActions` and both
 * buttons keep `heightIn(min = 48.dp)`: SkeletonParityTest reads the
 * source for both.
 *
 * P2 (Nov 2026): the Download pill is the narrow share of the row, so
 * the full cost label ("Download · 1080p · 1.3 GB") never fits it — it
 * wrapped mid-word ("Down / load…"). The pill shows the short verb
 * only ("Download", or "Downloaded" once the file is on the device);
 * the band and size already ride the Video row above, and the full
 * label stays the button's spoken name, so TalkBack still hears the
 * cost. The pill is widened a little (Play 1.75f / Download 1.25f)
 * and its content padding tightened so the short label fits on one
 * line at PIXEL_5 width and at 1.3x font scale.
 */
/**
 * Spacious progress lane (7 Dec 2026): the inline download row — a
 * dark in-flow card under the action buttons, never a white snackbar
 * and never covering list rows. It shows the active download for THIS
 * title: the rung's label, the real percent and bytes, the state
 * (Downloading / Queued / Paused / failed with its cause), and a
 * one-tap pause / resume / retry — all from the same ledger row the
 * Downloads screen reads, never a fake animation. The wave bar is
 * the M3 Expressive determinate [LinearWavyProgressIndicator] in
 * jade; a paused row dims it instead of hiding it, so a pause reads
 * as a pause and not a disappearance. A tap anywhere else on the card
 * opens Downloads. The row only ever renders while a download for
 * this title is moving or stopped — a landed file is the button's own
 * "✓ Downloaded", and a title with no download shows nothing here.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun DetailDownloadProgressRow(
    progress: DetailDownloadProgress,
    modifier: Modifier = Modifier,
    onAction: () -> Unit = {},
    onOpenDownloads: () -> Unit = {},
) {
    val action = detailDownloadActionFor(progress, hasLocalUri = false)
    val stateLabel = detailDownloadStateLabel(progress)
    val percentText = progress.percent?.let { " · $it%" }.orEmpty()
    val bytesLine = when (progress.state) {
        DeviceDownloadState.DOWNLOADING -> when {
            progress.stalled -> "Stalled — check connection"
            progress.bytesTotal > 0 ->
                "${QualityOption.formatBytes(progress.bytesDownloaded)} of " +
                    "${QualityOption.formatBytes(progress.bytesTotal)}$percentText"
            // UI-2027 lane 2: a download that has not moved a byte yet
            // says "Preparing…" — never "0 B downloaded", which reads as
            // stuck at 0% with no explanation.
            progress.bytesDownloaded <= 0 -> "Preparing…"
            else -> "${QualityOption.formatBytes(progress.bytesDownloaded)} downloaded"
        }
        DeviceDownloadState.QUEUED -> "Waiting to start"
        DeviceDownloadState.PAUSED -> if (progress.bytesTotal > 0) {
            "${QualityOption.formatBytes(progress.bytesDownloaded)} of " +
                "${QualityOption.formatBytes(progress.bytesTotal)} saved$percentText"
        } else {
            "${QualityOption.formatBytes(progress.bytesDownloaded)} saved"
        }
        DeviceDownloadState.FAILED ->
            (progress.failureReason ?: "Download failed") +
                (progress.percent?.let { " · $it% saved" } ?: "")
        DeviceDownloadState.PARTIAL ->
            progress.failureReason ?: "Partially saved — retry to finish the missing parts"
        DeviceDownloadState.READY -> "Downloaded"
    }
    val pauseSource = remember { MutableInteractionSource() }
    val resumeSource = remember { MutableInteractionSource() }
    Column(
        modifier = modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(16.dp))
            .background(MaterialTheme.colorScheme.surface)
            .clickable(onClick = onOpenDownloads)
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Icon(
                painter = painterResource(
                    when (progress.state) {
                        DeviceDownloadState.PAUSED -> R.drawable.ic_player_pause
                        DeviceDownloadState.FAILED,
                        DeviceDownloadState.PARTIAL -> R.drawable.ic_action_refresh
                        DeviceDownloadState.READY -> R.drawable.ic_action_check
                        else -> R.drawable.ic_action_download
                    },
                ),
                contentDescription = null,
                tint = MaterialTheme.colorScheme.primary,
                modifier = Modifier.size(18.dp),
            )
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = "${progress.label} · $stateLabel",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurface,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    text = bytesLine,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            when (action) {
                DetailDownloadAction.PAUSE -> {
                    IconButton(
                        onClick = onAction,
                        interactionSource = pauseSource,
                        modifier = Modifier
                            .pressScale(pauseSource)
                            .semantics { contentDescription = "Pause download" },
                    ) {
                        Icon(
                            painter = painterResource(R.drawable.ic_player_pause),
                            contentDescription = null,
                        )
                    }
                }
                DetailDownloadAction.RESUME, DetailDownloadAction.RETRY -> {
                    val label = if (action == DetailDownloadAction.RETRY) "Retry" else "Resume"
                    OutlinedButton(
                        onClick = onAction,
                        interactionSource = resumeSource,
                        modifier = Modifier
                            .heightIn(min = 48.dp)
                            .pressScale(resumeSource)
                            .semantics { contentDescription = "$label download" },
                    ) {
                        Text(label)
                    }
                }
                DetailDownloadAction.PLAY_LOCAL, DetailDownloadAction.NONE -> Unit
            }
        }
        if (progress.state == DeviceDownloadState.DOWNLOADING ||
            progress.state == DeviceDownloadState.QUEUED ||
            progress.state == DeviceDownloadState.PAUSED
        ) {
            LinearWavyProgressIndicator(
                progress = { progress.progress ?: Float.NaN },
                modifier = Modifier
                    .fillMaxWidth()
                    .alpha(if (progress.state == DeviceDownloadState.PAUSED) 0.45f else 1f),
                color = MaterialTheme.colorScheme.primary,
                trackColor = MaterialTheme.colorScheme.surfaceVariant,
            )
        }
    }
    PressHaptics(pauseSource)
    PressHaptics(resumeSource)
}

@Composable
private fun PrimaryActions(
    modifier: Modifier = Modifier,
    /** The Play label from the ViewModel: "Play", "Resume S1:E3 · 23 min left". */
    playLabel: String,
    playEnabled: Boolean,
    /** The press-in-flight guard: while true Play morphs into its spinner and a second tap is ignored. */
    playStarting: Boolean,
    /** DT-1, retired by P0-8: the determinate resolve progress — kept for API compatibility, ignored (see DetailContent). */
    playProgress: Float? = null,
    /** DT-1, retired by P0-8: the stage label ("Finding the best copy…") — kept for API compatibility, ignored (see DetailContent). */
    playStage: String? = null,
    onPlayPrimary: () -> Unit,
    /** The Download label: "Download", or "✓ Downloaded" when the file is already on this device. */
    downloadLabel: String,
    downloadEnabled: Boolean,
    /**
     * Spacious progress lane (7 Dec 2026): the active download for
     * this title, or null when nothing for it is moving. The Download
     * button morphs on it in place — ring + % while downloading,
     * "Paused" / "Retry" while stopped, check + "Downloaded" once it
     * lands — and the tap pauses / resumes / retries instead of
     * opening the sheet. Null keeps the exact idle button.
     */
    downloadProgress: DetailDownloadProgress? = null,
    onDownloadPrimary: () -> Unit,
    /**
     * P0-8: only the reason a greyed Play is greyed still shows, as one
     * line under the button — the "where it will play" helper is gone.
     */
    playHint: String? = null,
    /**
     * P0-8: only the reason a greyed Download is greyed still shows, as
     * one line under the button — the "what it will save" helper is gone.
     */
    downloadHint: String? = null,
    /** The dead end's way out: reload this title. */
    onTryAgain: () -> Unit = {},
    /** Why this title cannot be played, in the viewer's words — null when it can. */
    deadEndReason: String? = null,
) {
    Column(
        modifier = modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        // UI-fix P1-X1: press scale + haptic on the primary action.
        val playSource = remember { MutableInteractionSource() }
        PressHaptics(playSource)
        // Spacious progress lane: the Download button's own press
        // source, and the start confirmation — a brief spring scale
        // the moment a download for this title starts moving. The
        // pulse is a reaction to the real ledger state (QUEUED /
        // DOWNLOADING), never a timer on its own: it fires once per
        // transition into a moving state, rides the M3 Expressive
        // spatial spring, and settles in ~450 ms. Calm, no confetti,
        // no banner.
        val downloadSource = remember { MutableInteractionSource() }
        PressHaptics(downloadSource)
        var downloadStartPulse by remember { mutableStateOf(false) }
        var prevDownloadState by remember { mutableStateOf<DeviceDownloadState?>(null) }
        LaunchedEffect(downloadProgress?.id, downloadProgress?.state) {
            val moving = downloadProgress?.state == DeviceDownloadState.DOWNLOADING ||
                downloadProgress?.state == DeviceDownloadState.QUEUED
            if (moving && prevDownloadState != downloadProgress?.state) {
                downloadStartPulse = true
                try {
                    delay(450)
                } finally {
                    downloadStartPulse = false
                }
            }
            prevDownloadState = downloadProgress?.state
        }
        val downloadPulseScale by animateFloatAsState(
            targetValue = if (downloadStartPulse) 1.04f else 1f,
            animationSpec = MaterialTheme.motionScheme.defaultSpatialSpec(),
            label = "downloadStartPulse",
        )
        // P2 (Nov 2026): the pill shows the short verb only — the full
        // cost label ("Download · 1080p · 1.3 GB", "Download S1:E2 · …")
        // never fits the narrow pill and wrapped mid-word ("Down /
        // load…"). The band and size already ride the Video row above;
        // the full label stays the button's spoken name (below), so
        // TalkBack still hears the cost.
        val downloadDisplayLabel =
            if (downloadLabel.startsWith("✓")) "Downloaded" else "Download"
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Button(
                onClick = onPlayPrimary,
                enabled = playEnabled && !playStarting,
                interactionSource = playSource,
                modifier = Modifier
                    .weight(1.75f)
                    .heightIn(min = 48.dp)
                    .pressScale(playSource)
                    // Spacious pass (Dec 2026): the label paints on one
                    // line with an ellipsis now — the full label stays
                    // the button's spoken name, so TalkBack still hears
                    // the whole "Resume S1:E3 · 23 min left".
                    .semantics { contentDescription = playLabel },
                // MM UI/UX top-10 #4 (Dec 2026, double-verify corrected):
                // the white Play button — white bg, black text, 12dp
                // vertical / 28dp horizontal padding, 12dp radius,
                // 15sp/800 label (the MM reference is 15px; 15 is off the
                // M3 scale, so TypeScaleTest carries a named one-call-site
                // exception for this label only — UI-2027 lane 2).
                // The double-verify proved the reference
                // button's radius is 12px, so the old CircleShape + jade
                // fill are gone with it. The
                // 48dp height floor stays: it is this app's touch-target
                // floor, not the button's painted size. The Download pill
                // beside it keeps its tonal treatment — Play is the one
                // strong element on the page, everything else quiet.
                shape = RoundedCornerShape(12.dp),
                // D-29: a disabled Play keeps the same shape and language as the
                // enabled one — a tonal fill, not a dead grey slab. The reason it
                // cannot start rides right under the button, so the tonal state
                // is never mistaken for a working one.
                colors = ButtonDefaults.buttonColors(
                    containerColor = Color.White,
                    contentColor = Color.Black,
                    disabledContainerColor = Color.White.copy(alpha = 0.38f),
                    disabledContentColor = Color.Black.copy(alpha = 0.38f),
                ),
                contentPadding = PaddingValues(horizontal = 28.dp, vertical = 12.dp),
            ) {
                // P0-8: while a Play tap resolves, the button IS the
                // progress surface — an indeterminate spinner beside
                // "Finding the best copy…", never a bare "Starting…"
                // swap and never a full-screen spinner. The determinate
                // arc is gone: its fractions were stages, not progress.
                if (playStarting) {
                    CircularProgressIndicator(
                        modifier = Modifier.size(20.dp),
                        color = Color.Black,
                        strokeWidth = 2.5.dp,
                    )
                    Spacer(Modifier.width(8.dp))
                    Text(
                        text = "Finding the best copy…",
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                    )
                } else {
                    Icon(painterResource(R.drawable.ic_player_play_filled), contentDescription = null, modifier = Modifier.size(18.dp))
                    Spacer(Modifier.width(8.dp))
                    Text(
                        text = playLabel,
                        // MM top-10 #4: 15sp/800 — the reference label
                        // (15px; off the M3 scale, see the note above and
                        // the TypeScaleTest exception for this call site).
                        fontSize = brandSp(15),
                        fontWeight = FontWeight.ExtraBold,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }

            FilledTonalButton(
                onClick = onDownloadPrimary,
                enabled = downloadEnabled,
                interactionSource = downloadSource,
                modifier = Modifier
                    .weight(1.25f)
                    .heightIn(min = 48.dp)
                    .graphicsLayer {
                        scaleX = downloadPulseScale
                        scaleY = downloadPulseScale
                    }
                    .pressScale(downloadSource)
                    .testTag(PrimaryDownloadPillTag)
                    .semantics {
                        contentDescription = downloadProgress?.let { downloadMorphDescriptionFor(it) }
                            ?: downloadLabel
                    },
                shape = CircleShape,
                // Audit Q3 (1 Dec 2026): explicit colors — the default tonal
                // colors resolve to the coral secondaryContainer, which reads
                // as an error. A neutral dark container with jade content
                // keeps Download a quiet secondary next to the jade Play.
                colors = ButtonDefaults.filledTonalButtonColors(
                    containerColor = MaterialTheme.colorScheme.surfaceContainerHigh,
                    contentColor = MaterialTheme.colorScheme.primary,
                ),
                // P2 (Nov 2026): the default button padding (24dp a side)
                // leaves no room for the label in this narrow pill — the
                // tighter padding plus the short verb is what fits.
                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
            ) {
                // Verified-only downloads (Dec 2026): the pill spells the
                // prepare state out — a spinner + "Preparing…" while the
                // verdict is in flight. When nothing verified, the pill
                // reads "Download" at the normal button size, disabled:
                // the 12sp two-line "No download available" was the
                // smallest text on the page, and the reason line under
                // the pill ("No verified copy to save right now.")
                // already says it better. The exact label stays the
                // button's spoken name (the semantics above), so
                // TalkBack hears the full sentence either way.
                //
                // Spacious progress lane (7 Dec 2026): the pill morphs
                // in place on the live download — a determinate ring +
                // % while it moves (indeterminate while the total is
                // still unknown, never a guessed share), "Paused" /
                // "Retry" while it is stopped, check + "Downloaded"
                // once it lands. The morph rides the same state the
                // inline row paints, so the button and the row can
                // never disagree; the 2829 paths above (RETRY_LOAD /
                // REPREPARE / SHOW_NO_COPY) never reach a morph state,
                // because there is no download to morph on. The tap
                // pauses / resumes / retries in place.
                if (downloadLabel == DOWNLOAD_PREPARING_LABEL) {
                    CircularProgressIndicator(
                        modifier = Modifier.size(16.dp),
                        color = MaterialTheme.colorScheme.primary,
                        strokeWidth = 2.dp,
                    )
                    Spacer(Modifier.width(6.dp))
                    Text(
                        text = "Preparing…",
                        maxLines = 1,
                        softWrap = false,
                        overflow = TextOverflow.Ellipsis,
                    )
                } else if (downloadProgress != null) {
                    when (downloadProgress.state) {
                        DeviceDownloadState.DOWNLOADING -> {
                            CircularProgressIndicator(
                                progress = { downloadProgress.progress ?: Float.NaN },
                                modifier = Modifier.size(18.dp),
                                color = MaterialTheme.colorScheme.primary,
                                strokeWidth = 2.5.dp,
                            )
                            Spacer(Modifier.width(6.dp))
                            Text(
                                text = downloadMorphTextFor(downloadProgress),
                                maxLines = 1,
                                softWrap = false,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        DeviceDownloadState.QUEUED -> {
                            CircularProgressIndicator(
                                modifier = Modifier.size(18.dp),
                                color = MaterialTheme.colorScheme.primary,
                                strokeWidth = 2.5.dp,
                            )
                            Spacer(Modifier.width(6.dp))
                            Text(
                                text = downloadMorphTextFor(downloadProgress),
                                maxLines = 1,
                                softWrap = false,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        DeviceDownloadState.PAUSED -> {
                            Icon(painterResource(R.drawable.ic_player_pause), contentDescription = null, modifier = Modifier.size(18.dp))
                            Spacer(Modifier.width(6.dp))
                            Text(
                                text = downloadMorphTextFor(downloadProgress),
                                maxLines = 1,
                                softWrap = false,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        DeviceDownloadState.FAILED, DeviceDownloadState.PARTIAL -> {
                            Icon(painterResource(R.drawable.ic_action_refresh), contentDescription = null, modifier = Modifier.size(18.dp))
                            Spacer(Modifier.width(6.dp))
                            Text(
                                text = downloadMorphTextFor(downloadProgress),
                                maxLines = 1,
                                softWrap = false,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        DeviceDownloadState.READY -> {
                            Icon(painterResource(R.drawable.ic_action_check), contentDescription = null, modifier = Modifier.size(18.dp))
                            Spacer(Modifier.width(6.dp))
                            Text(
                                text = downloadMorphTextFor(downloadProgress),
                                maxLines = 1,
                                softWrap = false,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                    }
                } else {
                    Icon(painterResource(R.drawable.ic_action_download_filled), contentDescription = null, modifier = Modifier.size(18.dp))
                    Spacer(Modifier.width(6.dp))
                    Text(
                        text = downloadDisplayLabel,
                        maxLines = 1,
                        softWrap = false,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
        }
        // P0-8: the only line left under Play — why it is greyed. The
        // dead-end reason leads (F-12: the reason in the viewer's words);
        // the hint is the fallback when the page has no reason. An
        // enabled Play carries no helper: "Plays instantly…" and the
        // provider-page line are gone (the button label already says the
        // latter).
        if (!playEnabled) {
            (deadEndReason ?: playHint)?.let { reason ->
                Text(
                    text = reason,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
        // The dead end's way out, under the reason: reload the title.
        if (!playEnabled && deadEndReason != null) {
            TextButton(
                onClick = onTryAgain,
                modifier = Modifier.heightIn(min = 48.dp),
            ) {
                Text(stringResource(R.string.detail_try_again))
            }
        }
        // P0-8: the only line left under Download — why it is greyed
        // ("Nothing to save for this title.", "Downloads are off in Kids
        // Mode."). An enabled Download carries no helper.
        if (!downloadEnabled) {
            downloadHint?.let { hint ->
                Text(
                    text = hint,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

/**
 * P1-6 (Nov 2026): the visible quality control — a "Video:" row naming
 * the current pick, and nothing else on the page. The chip rail is gone:
 * locked bands rendered as greyed chips with a lock were a ransom row —
 * greyed chips advertising unavailability — and the rail duplicated the
 * browse sheet the "Video:" row already opens. Only entitled bands are
 * ever shown here (as the pick, and as rows in that sheet); a locked
 * band appears only as ONE upgrade affordance naming the top locked band
 * (the trailing "🔒 4K" chip on the Video row), which answers with the upsell the same way a locked
 * sheet row does. Hidden entirely when the title has no playable
 * qualities. The row and the affordance are at least 48dp, like every
 * other tap target on this page.
 */
@Composable
internal fun DetailQualitySelector(
    modifier: Modifier = Modifier,
    qualityOptions: List<QualityOption>,
    lockedBands: Set<String>,
    selectedBand: String?,
    onOpenQualitySheet: () -> Unit,
    onLockedQualityBand: () -> Unit = {},
) {
    // A band must never offer a copy that cannot play — the publisher
    // filters the same way, and the row re-checks, so a stale list can
    // never paint a dead band or a provider page.
    val playable = qualityOptions.filter { it.playsHere && !it.isProviderPage && it.streamId.isNotBlank() }
    val isAuto = selectedBand == null || selectedBand == LadderForScope.AUTO
    val selection = if (isAuto) {
        stringResource(R.string.detail_quality_auto)
    } else {
        bandDisplayName(selectedBand)
    }
    // The one upgrade affordance: the highest locked band among the
    // playable ones, best-first by the sheet's own band order. A locked
    // band that cannot play (dead, provider page) names nothing — it is
    // not an upgrade, it is a dead copy.
    val bandRank: (String) -> Int = { band ->
        SHEET_BAND_ORDER.indexOf(band.trim().lowercase()).takeIf { index -> index >= 0 } ?: Int.MAX_VALUE
    }
    val bestBand = playable.minByOrNull { bandRank(it.band) }?.band
    val topLockedBand = playable
        .filter { it.band in lockedBands }
        .minByOrNull { bandRank(it.band) }
        ?.band
    // Round-6 motion: the selector expands / collapses with an
    // AnimatedVisibility on the expressive spatial + effects specs —
    // it fades + rises in when quality options arrive, and out when
    // they empty, instead of popping. While empty the content is not
    // composed at all, so the "empty hides the selector" contract
    // (DetailQualitySelectorTest) holds exactly as before. The specs
    // come from RaddMotion (same M3 Expressive token values);
    // MaterialTheme.motionScheme exposes no such callables in
    // material3 1.5.0 (CI 45641979193).
    AnimatedVisibility(
        visible = playable.isNotEmpty(),
        enter = fadeIn(
            animationSpec = RaddMotion.defaultEffects(),
        ) + slideInVertically(
            initialOffsetY = { it / 4 },
            animationSpec = RaddMotion.defaultSpatial(),
        ),
        exit = fadeOut(
            animationSpec = RaddMotion.defaultEffects(),
        ) + slideOutVertically(
            targetOffsetY = { it / 4 },
            animationSpec = RaddMotion.defaultSpatial(),
        ),
    ) {
        // Spacious pass (Dec 2026): ONE 48dp row now — the Video pick on
        // the left, the "🔒 4K" upgrade chip trailing when a band is
        // locked. The chip is its own tap target inside the row (the
        // row opens the browse sheet, the chip answers with the upsell),
        // so both stay one tap and the selector is 48dp tall instead of
        // 96dp. Auto names its ceiling ("Video: Auto · up to 1080p");
        // a picked band names itself, as before. The chevron only
        // shows when there is no chip — the chip is the trailing
        // element then.
        val videoText = if (isAuto) {
            val upTo = bestBand?.let(::upgradeBandShortName)
            if (upTo != null) {
                "${stringResource(R.string.detail_video_quality)}: $selection · up to $upTo"
            } else {
                "${stringResource(R.string.detail_video_quality)}: $selection"
            }
        } else {
            "${stringResource(R.string.detail_video_quality)}: $selection"
        }
        Row(
            modifier = modifier
                .fillMaxWidth()
                .heightIn(min = 48.dp)
                .clickable(onClick = onOpenQualitySheet, role = Role.Button),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                text = videoText,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.weight(1f),
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            topLockedBand?.let { band ->
                // The single upsell on this page: a lock + the top
                // locked band, in the primary colour so it reads as an
                // action, not a muted label. The tap answers with the
                // upsell line; it never changes the pick. The full
                // sentence is the spoken name, so TalkBack hears what
                // the tap unlocks.
                Surface(
                    onClick = onLockedQualityBand,
                    shape = CircleShape,
                    color = MaterialTheme.colorScheme.primaryContainer,
                    modifier = Modifier
                        .heightIn(min = 48.dp)
                        .semantics { contentDescription = "Upgrade to unlock ${upgradeBandShortName(band)}" },
                ) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(4.dp),
                        modifier = Modifier.fillMaxHeight().padding(horizontal = 12.dp),
                    ) {
                        Icon(
                            painterResource(R.drawable.ic_action_lock),
                            contentDescription = null,
                            modifier = Modifier.size(16.dp),
                            tint = MaterialTheme.colorScheme.onPrimaryContainer,
                        )
                        Text(
                            text = upgradeBandShortName(band),
                            style = MaterialTheme.typography.bodySmall,
                            fontWeight = FontWeight.SemiBold,
                            color = MaterialTheme.colorScheme.onPrimaryContainer,
                        )
                    }
                }
            } ?: Icon(
                painterResource(R.drawable.ic_action_chevron_right),
                contentDescription = null,
                modifier = Modifier.size(20.dp),
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

/** P1-6: the short band name the upgrade affordance carries — "4K", never "4K Ultra HD". */
internal fun upgradeBandShortName(band: String): String = when (band.trim().lowercase()) {
    "2160p", "4k", "uhd" -> "4K"
    "fullhd", "fhd" -> "1080p"
    else -> band.trim()
}

// P0-9 (Nov 2026): CamWarningCard deleted outright — see the
// call-site note in DetailContent. No badge replacement: the cam
// signal is per print, not per quality band.

/**
 * 2-button detail (Nov 2026): the quality sheet — one component, three
 * modes, in the shared [PlayerSheet] container. One row per quality
 * band, best first, with the Auto row on top in PLAY and BROWSE modes. Each
 * row names its quality in plain words, shows the size when the server
 * named one (never invented), the data per hour in PLAY mode, and a
 * "Best for" line. Exactly one row carries the Recommended badge — the
 * Auto row in PLAY, 720p in DOWNLOAD. Locked rows show greyed with a
 * lock and "VIP only" and answer with the upsell when tapped; dead
 * rows show "No working link" and cannot be tapped. Host names, site
 * names, URLs, codec and HLS/m3u8 words never appear. A series
 * Download sheet shows its two rows at the top instead of quality
 * rows; a batch sheet shows the bands every ticked episode shares.
 * APP-02 (Phase 4): BROWSE mode only picks a band — a row tap selects
 * it and closes the sheet, nothing starts. The sheet closes the moment
 * a row is tapped — the row IS the confirmation — and the action starts
 * at once. (Named DetailQualitySheet because the player's own in-player
 * sheet already owns the name QualitySheet in this package.)
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun DetailQualitySheet(
    sheet: QualitySheetState,
    onPlayOption: (QualityOption) -> Unit,
    onDownloadOption: (QualityOption) -> Unit,
    onSeriesRow: (SeriesDownloadKind) -> Unit,
    onBatchBand: (String) -> Unit,
    onLockedRow: () -> Unit,
    onDismiss: () -> Unit,
    /** Audit Detail #1: BROWSE mode only — a row tap picks the band. */
    onSelectOption: (QualityOption) -> Unit = {},
    /** Audit Detail #1: BROWSE mode only — the Auto row picks Auto. */
    onSelectAuto: () -> Unit = {},
    /**
     * Spacious progress lane (7 Dec 2026): the ledger rows for this
     * title keyed by handle, so a DOWNLOAD row can show its own rung's
     * progress from the same source as the inline row.
     */
    downloadProgressByHandle: Map<String, DetailDownloadProgress> = emptyMap(),
) {
    PlayerSheet(onDismiss = onDismiss) {
        DetailQualitySheetContent(
            sheet = sheet,
            onPlayOption = onPlayOption,
            onDownloadOption = onDownloadOption,
            onSeriesRow = onSeriesRow,
            onBatchBand = onBatchBand,
            onLockedRow = onLockedRow,
            onSelectOption = onSelectOption,
            onSelectAuto = onSelectAuto,
            downloadProgressByHandle = downloadProgressByHandle,
        )
    }
}

/**
 * Audit Detail #1 (Nov 2026): the sheet's rows without their container —
 * the title, the series/batch rows, and one [DetailQualityRowView] per
 * quality band, with the tap dispatch (PLAY plays, DOWNLOAD saves,
 * BROWSE picks). Extracted from [DetailQualitySheet] so the row taps
 * are testable without the [PlayerSheet] dialog window: Robolectric
 * clicks land in the activity window, and a tap inside a
 * ModalBottomSheet never reaches its row (the node is found and
 * displayed, the click silently does nothing). The sheet itself is
 * still only ever shown through [DetailQualitySheet].
 */
@Composable
internal fun DetailQualitySheetContent(
    sheet: QualitySheetState,
    onPlayOption: (QualityOption) -> Unit,
    onDownloadOption: (QualityOption) -> Unit,
    onSeriesRow: (SeriesDownloadKind) -> Unit,
    onBatchBand: (String) -> Unit,
    onLockedRow: () -> Unit,
    /** Audit Detail #1: BROWSE mode only — a row tap picks the band. */
    onSelectOption: (QualityOption) -> Unit = {},
    /** Audit Detail #1: BROWSE mode only — the Auto row picks Auto. */
    onSelectAuto: () -> Unit = {},
    /** Spacious progress lane: the ledger rows for this title, keyed by handle. */
    downloadProgressByHandle: Map<String, DetailDownloadProgress> = emptyMap(),
) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp)
            .padding(bottom = 24.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            text = when {
                sheet.batchBands != null -> stringResource(R.string.detail_sheet_choose_save)
                sheet.nextEpisodeRow != null || sheet.wholeSeasonRow != null -> stringResource(R.string.detail_sheet_choose_what_save)
                sheet.mode == QualitySheetMode.PLAY -> stringResource(R.string.detail_sheet_choose_play)
                sheet.mode == QualitySheetMode.BROWSE -> stringResource(R.string.detail_sheet_choose_quality)
                else -> stringResource(R.string.detail_sheet_choose_save)
            },
            style = MaterialTheme.typography.titleLarge,
            fontWeight = FontWeight.SemiBold,
        )
        sheet.title?.let { title ->
            Text(
                text = title,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Spacer(Modifier.height(4.dp))
        sheet.nextEpisodeRow?.let { row ->
            DetailQualitySeriesRow(row = row, onClick = { onSeriesRow(row.kind) })
        }
        sheet.wholeSeasonRow?.let { row ->
            DetailQualitySeriesRow(row = row, onClick = { onSeriesRow(row.kind) })
        }
        val bands = sheet.batchBands
        if (bands != null) {
            for (band in bands) {
                DetailQualityBatchRow(
                    band = band,
                    isRecommended = band == sheet.recommendedBand,
                    onClick = { onBatchBand(band) },
                )
            }
            Text(
                text = "Saves ${sheet.batchEpisodes?.size ?: 0} episodes at the same quality.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        } else if (sheet.nextEpisodeRow == null && sheet.wholeSeasonRow == null) {
            for (row in sheet.rows) {
                DetailQualityRowView(
                    row = row,
                    // Spacious progress lane: a DOWNLOAD row shows its
                    // own rung's progress from the same ledger the
                    // inline row reads — same state, never a second
                    // source. Other modes keep their rows bare.
                    downloadProgress = if (sheet.mode == QualitySheetMode.DOWNLOAD) {
                        row.option?.streamId?.let { downloadProgressByHandle[it] }
                    } else {
                        null
                    },
                    onClick = {
                        val option = row.option
                        if (option == null) {
                            // The Auto row has no option: in browse
                            // mode it is a real pick (back to Auto);
                            // in PLAY mode it is already the choice
                            // and stays a dead tap — APP-01 owns
                            // that path (see the fix note).
                            if (sheet.mode == QualitySheetMode.BROWSE) onSelectAuto()
                            return@DetailQualityRowView
                        }
                        when (sheet.mode) {
                            QualitySheetMode.PLAY -> onPlayOption(option)
                            QualitySheetMode.DOWNLOAD -> onDownloadOption(option)
                            QualitySheetMode.BROWSE -> onSelectOption(option)
                        }
                    },
                    onLocked = onLockedRow,
                )
            }
        }
    }
}

/** One quality row of the detail sheet: plain words, real numbers only. */
@Composable
private fun DetailQualityRowView(
    row: QualitySheetRow,
    onClick: () -> Unit,
    onLocked: () -> Unit,
    /**
     * Spacious progress lane (7 Dec 2026): this rung's own download,
     * when one is moving or stopped — the same ledger row the inline
     * progress row paints. Null when the rung has no download (the
     * usual state) or when the sheet is not in DOWNLOAD mode.
     */
    downloadProgress: DetailDownloadProgress? = null,
) {
    // MM UI/UX top-10 #5: the server chip's active state, on the row that
    // IS the choice. The reference chip is 13px/700 with an 8px radius, a
    // red-tinted bg + #ff2a44 border + glow when active, and a green
    // #00e676 live dot. This app's accent is jade, never red (brand rule),
    // so the active row wears a jade border + jade glow over the
    // recommended container, and the live dot is the same green. The
    // Recommended marker is the current selection (BROWSE: the picked
    // band; PLAY: Auto; DOWNLOAD: the recommended band) — the dot marks
    // the copy that will actually play, and a tap on any other row moves
    // it. The radius drops 16dp → 8dp to match the chip.
    // UI-2027 lane 2: the row presses — scale 0.98 on press (the shared
    // pressScale with the row's own source, so the scale tracks the real
    // press), so a tap answers at once instead of reading dead.
    val rowPressSource = remember { MutableInteractionSource() }
    Surface(
        onClick = { if (row.isLocked) onLocked() else onClick() },
        enabled = !row.isDead,
        modifier = Modifier.pressScale(rowPressSource, pressedScale = 0.98f),
        interactionSource = rowPressSource,
        shape = RoundedCornerShape(8.dp),
        color = if (row.isRecommended) MaterialTheme.colorScheme.primaryContainer
        else MaterialTheme.colorScheme.surfaceVariant,
        border = if (row.isRecommended) {
            BorderStroke(1.dp, MaterialTheme.colorScheme.primary)
        } else {
            null
        },
        shadowElevation = if (row.isRecommended) 8.dp else 0.dp,
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(min = 48.dp)
                .padding(horizontal = 16.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            // The live dot: 8dp of green on the active row only, paint-only
            // (the row's spoken name already says "Recommended").
            if (row.isRecommended) {
                Box(
                    modifier = Modifier
                        .size(8.dp)
                        .background(RaddSuccess, CircleShape)
                        .clearAndSetSemantics { },
                )
                Spacer(Modifier.width(12.dp))
            }
            Column(modifier = Modifier.weight(1f)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        text = row.title,
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                    )
                    if (row.isRecommended) {
                        Spacer(Modifier.width(8.dp))
                        Text(
                            text = "★ Recommended",
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.primary,
                        )
                    }
                    if (row.isLocked) {
                        Spacer(Modifier.width(8.dp))
                        Icon(
                            painterResource(R.drawable.ic_action_lock),
                            contentDescription = null,
                            modifier = Modifier.size(16.dp),
                            tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        Spacer(Modifier.width(4.dp))
                        Text(
                            text = stringResource(R.string.detail_sheet_vip_only),
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
                // Spacious pass (Dec 2026): the four bodySmall lines
                // (size/data, Best for, copies, download note) — plus
                // the dead-row line when it applies — join into ONE
                // " · " line, max 2 lines. Same words, one row.
                val details = listOfNotNull(
                    listOfNotNull(row.sizeLine, row.dataPerHour)
                        .takeIf { it.isNotEmpty() }?.joinToString(" · "),
                    row.bestFor,
                    // The copies note carries its own leading "· " (it
                    // used to be a line of its own) — strip it, or the
                    // joined line reads "· · 2 more versions…".
                    row.copiesNote?.trimStart()?.removePrefix("·")?.trimStart()
                        ?.takeIf { it.isNotEmpty() },
                    row.downloadNote,
                    stringResource(R.string.detail_sheet_no_working_link).takeIf { row.isDead },
                ).joinToString(" · ").takeIf { it.isNotEmpty() }
                details?.let {
                    Text(
                        text = it,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                // Spacious progress lane: the rung's own progress, under
                // the details line — a slim jade bar (flat, not wavy:
                // the wave lives on the inline row only) plus the state
                // in plain words. Paused dims the bar; a failed rung
                // names its cause instead of a bar; a landed rung shows
                // its check. Same ledger row as the inline row, so the
                // sheet and the page can never disagree.
                downloadProgress?.let { rung ->
                    Spacer(Modifier.height(4.dp))
                    when (rung.state) {
                        DeviceDownloadState.READY -> {
                            Text(
                                text = "Downloaded ✓",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.primary,
                            )
                        }
                        DeviceDownloadState.FAILED, DeviceDownloadState.PARTIAL -> {
                            Text(
                                text = rung.failureReason ?: detailDownloadStateLabel(rung),
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        else -> {
                            LinearProgressIndicator(
                                progress = { rung.progress ?: Float.NaN },
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .height(4.dp)
                                    .alpha(if (rung.state == DeviceDownloadState.PAUSED) 0.45f else 1f),
                                color = MaterialTheme.colorScheme.primary,
                                trackColor = MaterialTheme.colorScheme.surfaceVariant,
                                strokeCap = StrokeCap.Round,
                            )
                            Spacer(Modifier.height(4.dp))
                            Text(
                                text = "${rung.percent?.let { "$it% · " }.orEmpty()}${detailDownloadStateLabel(rung)}",
                                style = MaterialTheme.typography.bodySmall,
                                color = if (rung.state == DeviceDownloadState.PAUSED) {
                                    MaterialTheme.colorScheme.onSurfaceVariant
                                } else {
                                    MaterialTheme.colorScheme.primary
                                },
                            )
                        }
                    }
                }
            }
        }
    }
}

/** One of the two top rows of a series Download sheet. */
@Composable
private fun DetailQualitySeriesRow(
    row: SeriesDownloadRow,
    onClick: () -> Unit,
) {
    Surface(
        onClick = onClick,
        shape = RoundedCornerShape(16.dp),
        color = MaterialTheme.colorScheme.surfaceVariant,
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(min = 48.dp)
                .padding(horizontal = 16.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = row.label,
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                )
                Text(
                    text = row.detail,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            Icon(
                painterResource(R.drawable.ic_action_download),
                contentDescription = null,
                modifier = Modifier.size(20.dp),
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

/** One band row of a batch sheet: the band every ticked episode shares. */
@Composable
private fun DetailQualityBatchRow(
    band: String,
    isRecommended: Boolean,
    onClick: () -> Unit,
) {
    Surface(
        onClick = onClick,
        shape = RoundedCornerShape(16.dp),
        color = if (isRecommended) MaterialTheme.colorScheme.primaryContainer
        else MaterialTheme.colorScheme.surfaceVariant,
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(min = 48.dp)
                .padding(horizontal = 16.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        text = bandDisplayName(band),
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                    )
                    if (isRecommended) {
                        Spacer(Modifier.width(8.dp))
                        Text(
                            text = "★ Recommended",
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.primary,
                        )
                    }
                }
                bestForLine(band)?.let {
                    Text(
                        text = it,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
    }
}

/** Action label for the My List toggle button under Play. */
internal fun favoriteActionLabel(isFavorite: Boolean): String =
    if (isFavorite) "Saved in My List" else "Save to My List"

/** Revyl 3424: collapsed synopsis cut at a word boundary, never mid-word. */
internal fun wordBoundaryEllipsis(text: String, visibleEnd: Int): String {
    val cut = text.take(visibleEnd.coerceIn(0, text.length))
    val lastSpace = cut.lastIndexOf(' ')
    return (if (lastSpace > 0) cut.take(lastSpace) else cut).trimEnd() + "\u2026"
}

@Composable
private fun ExpandableSynopsis(text: String) {
    var expanded by remember { mutableStateOf(false) }
    var hasOverflow by remember { mutableStateOf(false) }
    var collapsedText by remember(text) { mutableStateOf<String?>(null) }
    Column {
        Text(
            text = if (expanded) text else (collapsedText ?: text),
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurface,
            maxLines = if (expanded) Int.MAX_VALUE else 3,
            overflow = if (collapsedText != null && !expanded) TextOverflow.Clip else TextOverflow.Ellipsis,
            // D-31: the "Read more" affordance appears exactly when the text
            // is actually cut — a length gate hid it on short-but-tall text
            // and showed it on long-but-fitting text. The layout result is
            // the truth; a short synopsis that fits shows no button at all.
            onTextLayout = { result ->
                hasOverflow = result.hasVisualOverflow || collapsedText != null
                if (!expanded && collapsedText == null && result.hasVisualOverflow && result.lineCount >= 3) {
                    val end = result.getLineEnd(2, visibleEnd = true)
                    val cut = wordBoundaryEllipsis(text, end)
                    if (cut != collapsedText) collapsedText = cut
                }
            },
        )
        if (expanded || hasOverflow) {
            TextButton(
                onClick = { expanded = !expanded },
                // Detail review (Nov 2026, P1): the 48dp touch-target floor.
                modifier = Modifier.heightIn(min = 48.dp),
                contentPadding = PaddingValues(0.dp),
            ) {
                Text(if (expanded) "Show less" else "Read more")
            }
        }
    }
}

/**
 * Detail redesign (Nov 2026): one season, one row — "Season 1 — 12
 * episodes ›". The episodes live on the season's own sub-page, so this
 * row only says how many there are (the B2 guide total when the server
 * named one, "Full season" for a whole-season file) and where the tap
 * goes. A whole row, 48dp tall, so the target is a thumb, not a word.
 */
// P1-8 (Nov 2026): SeasonRow is gone with the sub-page link — the
// dropdown below is the one season control now. Its 48dp surface
// row (title + count + chevron) lives on in [SeasonDropdown].

/**
 * DT-4 (round 2, partial — no BOM): Detail's entrance motion, the Home
 * rail pattern: one staggered entrance per section (index × 60ms),
 * fade + short rise on the RaddMotion springs; reduced-motion users get
 * a plain fade. Paparazzi renders with a frozen clock, so in inspection
 * mode the entrance is already over and the golden shows what the phone
 * shows after it settles. The reload-failure banner is NOT wrapped — a
 * failure notice must be visible the moment it arrives, never after a
 * delay.
 * P2-12 (audit B-43): the visibility now reads the parent's entered set
 * ([enteredIds], the My List pattern, owned by [DetailContent] above the
 * LazyColumn) instead of the wrapper's own local state — which died with
 * the recycled slot, so a section that scrolled out and back replayed
 * its entrance. Once a section's index is in the set, the section
 * renders settled.
 */
@Composable
private fun DetailEntrance(
    index: Int,
    enteredIds: Set<Int>,
    onEntered: (Int) -> Unit,
    modifier: Modifier = Modifier,
    content: @Composable () -> Unit,
) {
    val inInspectionMode = LocalInspectionMode.current
    val reduceMotion = rememberReduceMotion()
    val isEntered = index in enteredIds
    LaunchedEffect(index) {
        if (inInspectionMode) return@LaunchedEffect
        if (index in enteredIds) return@LaunchedEffect
        delay(index * 60L)
        onEntered(index)
    }
    // Round-6 motion: the stagger rides the M3 Expressive tokens.
    // MaterialTheme.motionScheme does NOT expose defaultEffects() /
    // defaultSpatial() as callables in material3 1.5.0 (CI
    // 45641979193), so the specs come from RaddMotion, which carries
    // the same token values (0.8/380 spatial, 1.0/1600 effects) for
    // call sites outside a MaterialTheme scope — same springs, same
    // pixels, no double source (Theme.kt, S7).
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

/**
 * P1-8 (Nov 2026): the one season control — a dropdown, Netflix
 * shape. One row names the season on screen ("Season 1 · 2
 * episodes"); tapping it opens the menu with every season, the
 * current one ticked. A single-season title shows the row with no
 * menu — there is nothing to switch between, so no chevron and no
 * tap target. The selection itself lives in the ViewModel
 * ([DetailContent]'s episodeRowSeason); this composable only paints
 * it. The old season chips + swipeable episode row are gone with
 * the two-paths problem they were.
 */
@Composable
internal fun SeasonDropdown(
    seasons: List<SeasonGroup>,
    selectedSeason: Int,
    onSelectSeason: (Int) -> Unit,
    modifier: Modifier = Modifier,
) {
    var expanded by remember { mutableStateOf(false) }
    val selected = seasons.firstOrNull { it.number == selectedSeason } ?: return
    Box(modifier = modifier.fillMaxWidth()) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(min = 48.dp)
                .clip(RoundedCornerShape(12.dp))
                .background(MaterialTheme.colorScheme.surface)
                .then(
                    if (seasons.size > 1) {
                        Modifier.clickable(onClick = { expanded = true }, role = Role.Button)
                    } else {
                        Modifier
                    },
                )
                .padding(horizontal = 12.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                // Spacious pass (Dec 2026): the count rides inline
                // after the name in ONE Text — "Season 1 · 2 episodes"
                // — instead of a second Text that could wrap or drift
                // apart from the name at large font scales.
                text = "Season ${selected.number} · ${selected.episodeCountLabel}",
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
                color = MaterialTheme.colorScheme.onSurface,
                modifier = Modifier.weight(1f),
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            if (seasons.size > 1) {
                Icon(
                    painterResource(R.drawable.ic_action_keyboard_arrow_down),
                    contentDescription = null,
                    modifier = Modifier.size(20.dp),
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
        if (seasons.size > 1) {
            DropdownMenu(
                expanded = expanded,
                onDismissRequest = { expanded = false },
            ) {
                seasons.forEach { season ->
                    DropdownMenuItem(
                        text = { Text("Season ${season.number} · ${season.episodeCountLabel}") },
                        onClick = {
                            expanded = false
                            onSelectSeason(season.number)
                        },
                        trailingIcon = if (season.number == selectedSeason) {
                            {
                                Icon(
                                    painterResource(R.drawable.ic_action_check),
                                    contentDescription = null,
                                    tint = MaterialTheme.colorScheme.primary,
                                )
                            }
                        } else {
                            null
                        },
                    )
                }
            }
        }
    }
}

/**
 * P1-8 (Nov 2026): one episode as a row in the inline list — the
 * still (or the episode-number fallback), "Episode N" + title, the
 * watched tick and the jade "Next" mark, and a 48dp download button.
 * The whole row plays the episode; only the download icon downloads
 * it. The spoken name is the SeasonScreen wording ("Episode 3, next
 * to watch"), so a TalkBack user hears the same sentence on both
 * pages. The still is 80dp wide (spacious pass, Dec 2026, down from
 * 96dp): big enough to read, small enough that the list stays a list.
 */
/**
 * Frame-audit T6 (29 Nov 2026): one stable plain-words sub-line per
 * episode — "720p · Hindi audio · English subtitles". The row used to
 * print the episode's raw release title ("1080p WEB-DL · H264 · Hindi
 * + …", or a bare filename fragment like "Episode 1 [Hindi Sub]"), and
 * the winning title changed between visits because the prints arrive in
 * no stable order. The sub-line now derives only from the prints'
 * structured fields — the best resolution, the known audio languages,
 * the known subtitle languages — so the same episode reads the same on
 * every visit, and a filename or codec string never renders. Null when
 * the prints carry none of the three (the row then shows the title
 * alone, never the raw title).
 */
internal fun episodeSubLine(episode: EpisodeGroup): String? {
    val parts = mutableListOf<String>()
    episode.prints.firstOrNull { it.resolution != Resolution.UNKNOWN }
        ?.resolution?.wire?.takeIf { it.isNotBlank() }?.let { parts.add(it) }
    val audio = episode.prints.flatMap { it.languages }.map { it.trim() }
        .filter { isKnownLanguage(it) }.distinct()
    if (audio.isNotEmpty()) parts.add(audio.joinToString(", ") + " audio")
    val subtitles = episode.prints.filter { it.subtitlesAvailable }
        .flatMap { it.subtitleLangs }.map { it.trim() }
        .filter { isKnownLanguage(it) }.distinct()
    if (subtitles.isNotEmpty()) parts.add(subtitles.joinToString(", ") + " subtitles")
    return parts.joinToString(" · ").ifBlank { null }
}

@Composable
internal fun EpisodeListRow(
    episode: EpisodeGroup,
    isWatched: Boolean,
    isNext: Boolean,
    onPlay: () -> Unit,
    onDownload: () -> Unit,
    modifier: Modifier = Modifier,
    // Audit Q9 (Dec 2026): the work's poster art, for the episode thumb when
    // the episode carries no still — the poster reads as the episode, where
    // the solid glyph tile read as a missing image. Null when the work has
    // no poster; the row then keeps the glyph tile.
    posterUrl: String? = null,
    /** Test-only seams, like [CatalogImage]'s own: a test hands its loader here. */
    imageLoader: ImageLoader? = null,
    /** Test-only seam, like [CatalogImage]'s own: force past the metered-data gate. */
    forceLoad: Boolean = false,
    /**
     * Season quality switch (Dec 2026): the band this episode will
     * play ("720p", or "Auto · 720p" when Auto chose it), or the
     * plain text "No copy" when it has no playable copy. Null (the
     * default) means the caller provides no quality info at all, and
     * the row shows nothing here — so tests and previews that pass
     * nothing keep their existing screenshots.
     */
    qualityLabel: String? = null,
    /**
     * Season quality switch (Dec 2026): tap the chip to open this
     * episode's quality sheet. Null when there is no copy to choose
     * from — the chip is then plain text, not a button.
     */
    onQualityClick: (() -> Unit)? = null,
    /**
     * Season quality switch (Dec 2026): false when the episode has
     * no copy that can be saved — the download icon is veiled
     * instead of opening a sheet with nothing in it.
     */
    downloadEnabled: Boolean = true,
) {
    // P1-8: EpisodeGroup carries no playable flag of its own — the
    // same derivation SeasonScreen's seasonTiles uses: any print that
    // plays here or opens a provider page.
    val playable = episode.prints.any { it.playableHere || it.opensProviderPage }
    val description = when {
        !playable -> "Episode ${episode.numberWithinSeason}, no playable copy"
        isNext -> "Episode ${episode.numberWithinSeason}, next to watch"
        isWatched -> "Episode ${episode.numberWithinSeason}, watched"
        else -> "Episode ${episode.numberWithinSeason}"
    }
    val episodeSource = remember { MutableInteractionSource() }
    // Audit Q19 (Dec 2026): set when the still's CatalogImage reports a
    // definitive failure — the row then falls through to the poster
    // instead of sitting on the still's error slot. Keyed on the still
    // URL, so a new episode starts unfailed.
    var stillFailed by remember(episode.stillUrl) { mutableStateOf(false) }
    PressHaptics(episodeSource)
    Row(
        modifier = modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(MaterialTheme.colorScheme.surface)
            .clickable(onClick = onPlay, role = Role.Button, interactionSource = episodeSource)
            .pressScale(episodeSource)
            .semantics { contentDescription = description }
            .padding(start = 8.dp, top = 6.dp, bottom = 6.dp, end = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Box(
            modifier = Modifier
                .width(80.dp)
                .aspectRatio(CardGeometry.WIDE_ART_ASPECT),
            contentAlignment = Alignment.Center,
        ) {
            if (!episode.stillUrl.isNullOrBlank() && !stillFailed) {
                CatalogImage(
                    url = episode.stillUrl,
                    contentDescription = null,
                    modifier = Modifier.fillMaxSize(),
                    // Speed audit S-7 (Dec 2026): an 80 dp 16:9 still.
                    surface = ImageSurface.Still,
                    fallbackLabel = "E${episode.numberWithinSeason}",
                    // Screenshot pass 3 (30 Nov 2026): episode stills
                    // are focal art like the hero — an 8 s loading
                    // deadline, not 30 s, so a stalled still falls back
                    // to the "E1" tile while the viewer is still looking.
                    loadingDeadlineMs = 8_000L,
                    // Audit Q19 (Dec 2026): a non-blank still that fails
                    // to load used to strand the row on the error slot
                    // while the live poster was never tried — the chain
                    // branched on blankness, not on load outcome. When
                    // the still has definitively failed, fall through to
                    // the poster below instead.
                    onLoadFailed = { stillFailed = true },
                    imageLoader = imageLoader,
                    forceLoad = forceLoad,
                )
            } else if (!posterUrl.isNullOrBlank()) {
                // Audit Q9 (Dec 2026): no still — the work's poster art is
                // the episode thumb instead of the solid glyph tile. Same
                // 8 s deadline and the same "E1" fallback, so a dead poster
                // still lands on the tile.
                CatalogImage(
                    url = posterUrl,
                    contentDescription = null,
                    modifier = Modifier.fillMaxSize(),
                    // Speed audit S-7 (Dec 2026): the poster in the 80 dp
                    // 16:9 still slot, same size as the still it replaces.
                    surface = ImageSurface.Still,
                    fallbackLabel = "E${episode.numberWithinSeason}",
                    loadingDeadlineMs = 8_000L,
                    imageLoader = imageLoader,
                    forceLoad = forceLoad,
                )
            } else {
                ImageFallbackCard(
                    modifier = Modifier.fillMaxSize(),
                    label = "E${episode.numberWithinSeason}",
                )
            }
            if (isWatched) {
                Box(
                    modifier = Modifier
                        .align(Alignment.TopEnd)
                        .padding(6.dp)
                        .size(24.dp)
                        .clip(CircleShape)
                        .background(MaterialTheme.colorScheme.primary),
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(
                        painterResource(R.drawable.ic_action_check_filled),
                        contentDescription = null,
                        modifier = Modifier.size(14.dp),
                        tint = MaterialTheme.colorScheme.onPrimary,
                    )
                }
            }
            if (isNext) {
                Box(
                    modifier = Modifier
                        .align(Alignment.BottomStart)
                        .padding(6.dp)
                        .clip(RoundedCornerShape(4.dp))
                        .background(MaterialTheme.colorScheme.primary),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(
                        text = "Next",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onPrimary,
                        modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                    )
                }
            }
        }
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = "Episode ${episode.numberWithinSeason}",
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = FontWeight.SemiBold,
                color = MaterialTheme.colorScheme.onSurface,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            // Frame-audit T6: the second line is the stable
            // plain-words sub-line ([episodeSubLine]), never the raw
            // release title — the title field carries filenames and
            // codec jargon ("1080p WEB-DL · H264"), and it changed
            // between visits.
            episodeSubLine(episode)?.let { subLine ->
                Text(
                    text = subLine,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
        // Season quality switch (Dec 2026): the band this episode
        // will play, as a small chip — tap it to pick a different
        // one for this episode. "No copy" (passed as the label) is
        // plain text, not a button. Null means the caller provides
        // no quality info, and the row shows nothing here.
        if (qualityLabel != null) {
            Box(
                modifier = Modifier
                    .clip(RoundedCornerShape(8.dp))
                    .background(MaterialTheme.colorScheme.surfaceVariant)
                    .then(
                        if (onQualityClick != null) {
                            Modifier.clickable(
                                onClick = onQualityClick,
                                role = Role.Button,
                            )
                        } else {
                            Modifier
                        },
                    )
                    .padding(horizontal = 8.dp, vertical = 4.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    text = qualityLabel,
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                )
            }
        }
        IconButton(
            onClick = onDownload,
            enabled = downloadEnabled,
            modifier = Modifier.size(48.dp),
        ) {
            Icon(
                painterResource(R.drawable.ic_action_download),
                contentDescription = "Download episode ${episode.numberWithinSeason}",
                modifier = Modifier.size(22.dp),
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

/**
 * P1-8 (Nov 2026): the Details block — what the hero used to carry
 * as decoration, as information. Genres ride as wrapping chips (no
 * scroll, no fade: they are facts here, not a filter). Languages is
 * the old "Audio & Subtitles" line, renamed to match the screen it
 * opens, with its value beside it. Match % carries its own
 * disclosure: the % is an on-device estimate, and the row says how
 * it is computed instead of leaving the number unexplained. The
 * "Details" header itself lives with the caller, outside the
 * entrance — see the details item above.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun DetailsSection(
    genres: List<String>,
    audioLine: String?,
    matchPercent: Int?,
    onOpenLanguages: () -> Unit,
    modifier: Modifier = Modifier,
) {
    var showMatchInfo by remember { mutableStateOf(false) }
    Column(
        modifier = modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        // Audit Q4 (2 Dec 2026): genres only — the capability chips
        // ("Available to watch", "Downloadable", "1080p", ...) left this
        // block; capabilities live in the Play/Download area now.
        if (genres.isNotEmpty()) {
            FlowRow(
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                genres.forEach { CapabilityChip(it) }
            }
        }
        audioLine?.let { line ->
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .heightIn(min = 48.dp)
                    .clip(RoundedCornerShape(12.dp))
                    .background(MaterialTheme.colorScheme.surface)
                    .clickable(onClick = onOpenLanguages, role = Role.Button)
                    .padding(horizontal = 12.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = "Languages",
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.SemiBold,
                        color = MaterialTheme.colorScheme.onSurface,
                    )
                    Text(
                        text = line,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                Icon(
                    painterResource(R.drawable.ic_action_chevron_right),
                    contentDescription = null,
                    modifier = Modifier.size(20.dp),
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
        matchPercent?.let { percent ->
            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .heightIn(min = 48.dp)
                        .clip(RoundedCornerShape(12.dp))
                        .background(MaterialTheme.colorScheme.surface)
                        .clickable(
                            onClick = { showMatchInfo = !showMatchInfo },
                            role = Role.Button,
                        )
                        .padding(horizontal = 14.dp, vertical = 12.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        text = "How we compute Match %",
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = FontWeight.SemiBold,
                        color = MaterialTheme.colorScheme.onSurface,
                        modifier = Modifier.weight(1f),
                    )
                    Text(
                        text = "$percent%",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.primary,
                    )
                    Icon(
                        painterResource(R.drawable.ic_action_keyboard_arrow_down),
                        contentDescription = null,
                        modifier = Modifier.size(20.dp),
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                AnimatedVisibility(visible = showMatchInfo) {
                    Text(
                        text = "Match is our estimate of how much you'll like this title. " +
                            "It compares this title with ones you've watched, saved or followed " +
                            "— shared genres, language and similar titles — plus your thumbs-up " +
                            "votes. It is a guide, not a guarantee.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(horizontal = 4.dp),
                    )
                }
            }
        }
    }
}

// P1-8 (Nov 2026): EpisodeCard is gone with the swipeable row —
// its still + number + title + tick + "Next" + download live on in
// [EpisodeListRow], laid out as a row instead of a card.

/**
 * The spoken name for a print card's best-option line. The painted text is
 * the tier plus the playability ("Standard · Plays here"), and two prints at
 * one quality share it — so the spoken line carries the print's own facts
 * (its codec/size detail line) and its version number, and each card speaks
 * differently while the painted text stays the short label. Robo run 6.
 * Pure, so PrintCardSpokenLabelTest pins it.
 */
internal fun printSpokenLabel(print: RankedPrint, copyIndex: Int, copyTotal: Int): String =
    buildString {
        append(print.bestOptionLabel.orEmpty())
        if (print.detailLine.isNotBlank()) append(" · ").append(print.detailLine)
        if (copyTotal > 1) append(", version $copyIndex of $copyTotal")
    }

/**
 * One consolidated "Audio & Subtitles" line for the detail page, built
 * from the prints' own data: the audio languages across every print
 * (in first-seen order, de-duplicated), and the subtitle languages where
 * any print carries them. Null when neither exists — a title with no
 * language data shows no line at all, never an empty "Audio:" label.
 * Pure, so DetailAudioLineTest pins it.
 */
internal fun audioSubtitleLine(
    prints: List<RankedPrint>,
    /**
     * Audit Detail #4 (Nov 2026): the work's own languages, from its
     * language column. An audio language outside that set is a dubbed
     * track, and the row says so — otherwise the row contradicts the
     * header ("English" work, "Audio: Hindi"). Empty means the work's
     * languages are unknown, so nothing is marked.
     */
    originalLanguages: List<String> = emptyList(),
): String? {
    // The server's language lists carry the literal words "Unknown" and
    // "N/A" where a print's language was never recorded — a missing value,
    // not a language — so drop those the same way the detail meta line
    // already does, instead of printing "Audio: Unknown".
    val audio = prints.flatMap { it.languages }.map { it.trim() }
        .filter { isKnownLanguage(it) }.distinct()
    val subtitles = prints.filter { it.subtitlesAvailable }
        .flatMap { it.subtitleLangs }.map { it.trim() }
        .filter { isKnownLanguage(it) }.distinct()
    // Detail review (Nov 2026, P1): the first real surround layout
    // across the prints — "5.1" or "7.1" only, never "unknown". Prints
    // arrive best-first, so this is the best print's layout when it
    // has one.
    val layout = prints.firstNotNullOfOrNull { it.channelLayout }
    if (audio.isEmpty() && subtitles.isEmpty()) return null
    val originals = originalLanguages.map { it.trim().lowercase() }.toSet()
    return buildString {
        if (audio.isNotEmpty()) {
            append("Audio: ").append(audio.joinToString(", ") { lang ->
                if (originals.isNotEmpty() && lang.lowercase() !in originals) "$lang (dubbed)" else lang
            })
            layout?.let { append(" · ").append(it) }
        }
        if (subtitles.isNotEmpty()) {
            if (isNotEmpty()) append(" · ")
            append("Subtitles: ").append(subtitles.joinToString(", "))
        }
    }
}

// ── Platform helpers (share keeps the app's own copy honest) ────────────────
private fun shareTitle(context: Context, post: PostDetail, onShared: () -> Unit = {}) {
    val title = post.cleanTitle?.takeIf { it.isNotBlank() } ?: post.title
    // The template is the operator's words; the link is the app's own deep
    // link to the title's page — a share that only says "check this out"
    // leaves the receiver with nowhere to go.
    val text = Brand.copy("share_template", "", "title" to title) +
        "\n" + DeepLinks.detailUri(post.id)
    val intent = Intent(Intent.ACTION_SEND).apply {
        type = "text/plain"
        putExtra(Intent.EXTRA_SUBJECT, title)
        putExtra(Intent.EXTRA_TEXT, text)
    }
    try {
        context.startActivity(Intent.createChooser(intent, "Share via").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        // The chooser firing is the share, as far as this phone can know.
        // (Sharing used to report to the server for a coin grant; that
        // report is gone with coins, 2026-11-17.)
        onShared()
    } catch (_: Exception) {
        Toast.makeText(context, "No share target available", Toast.LENGTH_SHORT).show()
    }
}

internal fun openInExternalPlayer(context: Context, url: String) {
    try {
        val intent = Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(Uri.parse(url), "video/*")
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        context.startActivity(Intent.createChooser(intent, "Play stream with…"))
    } catch (_: Exception) {
        try {
            context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        } catch (_: Exception) {
            Toast.makeText(context, "No player or browser installed", Toast.LENGTH_SHORT).show()
        }
    }
}
