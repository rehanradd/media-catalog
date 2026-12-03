package com.raddstream.app.ui.screens

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.compose.runtime.collectAsState
import com.raddstream.app.R
import com.raddstream.app.network.models.Post
import com.raddstream.app.ui.components.ContinueWatchingRow
import com.raddstream.app.ui.components.MediaRail
import com.raddstream.app.ui.components.PosterCard
import com.raddstream.app.ui.components.SectionHeader
import com.raddstream.app.ui.components.SeeAllButton
import com.raddstream.app.viewmodel.AccountOverviewUiState
import com.raddstream.app.viewmodel.AccountViewModel

/**
 * The dashboard: one screen that answers "where do I stand?" — the
 * membership, from the server's own read, with a door to the profile.
 * (The coin balance and the streak lived here until coins and daily
 * check-in were removed 2026-11-17.) A guest (no account yet) sees the
 * same doors with the numbers replaced by the honest "sign in to see
 * this" — the screen never invents a membership for someone who has none.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DashboardScreen(
    onBackClick: () -> Unit,
    onOpenProfile: () -> Unit,
    onOpenVipUpgrade: () -> Unit,
    // Screenshot pass 2, issue 10 (30 Nov 2026): the Dashboard's My List
    // section needs out to the full list, into a saved title, and — when
    // the list is empty — to the catalog. Defaulted so the paywall tests
    // keep rendering DashboardContent without them.
    onOpenMyList: () -> Unit = {},
    onPostClick: (Post) -> Unit = {},
    onBrowseClick: () -> Unit = {},
    // Screenshot pass 3, issue 10 (30 Nov 2026): the Library section's
    // doors out to Downloads and Watch History. Defaulted for the same
    // reason as the pass-2 params above.
    onOpenDownloads: () -> Unit = {},
    onOpenWatchHistory: () -> Unit = {},
    viewModel: AccountViewModel = hiltViewModel(),
) {
    val state by viewModel.uiState.collectAsState()
    DashboardContent(
        state = state,
        onBackClick = onBackClick,
        onOpenProfile = onOpenProfile,
        onOpenVipUpgrade = onOpenVipUpgrade,
        onOpenMyList = onOpenMyList,
        onPostClick = onPostClick,
        onBrowseClick = onBrowseClick,
        onOpenDownloads = onOpenDownloads,
        onOpenWatchHistory = onOpenWatchHistory,
    )
}

/**
 * The dashboard's body, split from the screen so tests can render it with
 * a fake state (the Home pattern: HomeScreen + HomeContent). Gate OFF
 * means every viewer is premium, so the membership card says so and
 * offers no upsell; gate ON shows the VIP state instead.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DashboardContent(
    state: AccountOverviewUiState,
    onBackClick: () -> Unit,
    onOpenProfile: () -> Unit,
    onOpenVipUpgrade: () -> Unit,
    onOpenMyList: () -> Unit = {},
    onPostClick: (Post) -> Unit = {},
    onBrowseClick: () -> Unit = {},
    onOpenDownloads: () -> Unit = {},
    onOpenWatchHistory: () -> Unit = {},
) {
    Scaffold(
        containerColor = MaterialTheme.colorScheme.background,
        topBar = {
            TopAppBar(
                title = { Text("Dashboard") },
                navigationIcon = {
                    IconButton(onClick = onBackClick) {
                        Icon(painterResource(R.drawable.ic_action_arrow_left), contentDescription = "Back")
                    }
                },
            )
        },
    ) { contentPadding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(contentPadding)
                .verticalScroll(rememberScrollState())
                .padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            if (state.isLoading) {
                Text(
                    "Loading your account…",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            if (!state.signedIn && state.paywallVisible) {
                Text(
                    "Sign in from Settings to see your membership here.",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            Card(
                colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text("Membership", style = MaterialTheme.typography.labelLarge)
                    if (!state.paywallVisible) {
                        // Free launch: the gate is OFF, so every viewer is
                        // premium — the card says so and offers no upsell.
                        Text(
                            "Premium",
                            style = MaterialTheme.typography.headlineMedium,
                            fontWeight = FontWeight.Bold,
                        )
                        Text(
                            "All qualities and downloads included.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    } else {
                        Text(
                            if (state.isVip) "VIP — active" else "Free",
                            style = MaterialTheme.typography.headlineMedium,
                            fontWeight = FontWeight.Bold,
                        )
                        if (!state.isVip) {
                            Text(
                                "VIP unlocks the higher qualities and direct downloads.",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                            Spacer(Modifier.height(8.dp))
                            OutlinedButton(onClick = onOpenVipUpgrade, modifier = Modifier.fillMaxWidth()) {
                                Text("See VIP options")
                            }
                        }
                    }
                }
            }
            // Audit Q13 (Dec 2026): the stats row — where the viewer
            // stands, in three numbers the state already carries: titles
            // saved, titles downloaded, hours watched. All three are
            // device-local, so they read for guests too, like the Library
            // doors below.
            DashboardStatsRow(
                saved = state.myList.size,
                downloaded = state.downloadsCount,
                watched = formatWatchedHours(state.watchedMs),
            )
            // Audit Q13 (Dec 2026): Continue Watching, when populated —
            // the same resume rows Home shows, at most three, tapping one
            // opens its title. No remove here: removal lives on Home (see
            // ContinueWatchingRow), and an empty list renders no section
            // at all rather than an empty rail.
            if (state.continueWatching.isNotEmpty()) {
                SectionHeader(title = "Continue watching")
                state.continueWatching.take(3).forEach { tile ->
                    ContinueWatchingRow(
                        tile = tile,
                        onClick = { onPostClick(tile.post) },
                        horizontalPadding = 0.dp,
                    )
                }
            }
            // Screenshot pass 3, issue 10 (30 Nov 2026): the Dashboard
            // was a membership card plus a My List preview — no Library.
            // The section groups the three doors to the viewer's own
            // stuff (My List, Downloads, Watch History) with live
            // counts, above the My List preview rail. "Library" is the
            // section's name, not a rename: My List keeps its name
            // everywhere (app-100 rule). A count of 0 reads as an empty
            // library, not a broken one — the doors are always there.
            SectionHeader(title = "Library")
            LibraryDoorRow(
                label = "My List",
                count = state.myList.size,
                iconRes = R.drawable.ic_tab_my_list,
                onClick = onOpenMyList,
            )
            LibraryDoorRow(
                label = "Downloads",
                count = state.downloadsCount,
                iconRes = R.drawable.ic_action_download,
                onClick = onOpenDownloads,
            )
            LibraryDoorRow(
                label = "Watch History",
                count = state.historyCount,
                iconRes = R.drawable.ic_action_history,
                onClick = onOpenWatchHistory,
            )
            // Screenshot pass 2, issue 10 (30 Nov 2026): the Dashboard was
            // a membership card and a door — no Library, no My List. The
            // saved titles live on the device already (the same rows My
            // List reads), so the section previews them here: a poster rail
            // with a See all into the full list, and — when nothing is
            // saved yet — the same empty copy and Browse way out My List
            // itself shows, not a bare sentence.
            SectionHeader(
                title = "My List",
                action = {
                    if (state.myList.isNotEmpty()) {
                        SeeAllButton(
                            onClick = onOpenMyList,
                            contentDescription = "See all My List",
                        )
                    }
                },
            )
            if (state.myList.isEmpty()) {
                Text(
                    stringResource(R.string.mylist_empty_message),
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                OutlinedButton(onClick = onBrowseClick, modifier = Modifier.fillMaxWidth()) {
                    Text(stringResource(R.string.mylist_browse_titles))
                }
            } else {
                // The column already pads 16dp: the rail starts at 0 and
                // keeps no end padding of its own, so the last card never
                // sits flush against the screen edge when fully scrolled.
                MediaRail(
                    items = state.myList,
                    key = { it.id },
                    contentPadding = PaddingValues(0.dp),
                ) { post ->
                    PosterCard(post = post, onClick = { onPostClick(post) })
                }
            }
            // Audit 3-17 (Dec 2026): the empty state offers one way out —
            // "Browse Titles". The "Your profile" button below used to sit
            // under it too, a second generic button that just navigated
            // back to Profile (the screen this one was opened from). It
            // stays as the column's last element while My List has posters
            // — the scroll anchor the My List tests use — but an empty
            // My List gets a single honest way out.
            if (state.myList.isNotEmpty()) {
                OutlinedButton(onClick = onOpenProfile, modifier = Modifier.fillMaxWidth()) {
                    Text("Your profile")
                }
            }
            state.loadError?.let { error ->
                Text(
                    error,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

/**
 * One Library door: a leading icon, a label, a live count, and a
 * chevron — 56dp, full-width tap (the Profile hub-row pattern). The
 * test tag is the label slugified, so a test can find one door without
 * depending on the count text.
 */
@Composable
private fun LibraryDoorRow(
    label: String,
    count: Int,
    iconRes: Int,
    onClick: () -> Unit,
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .height(56.dp)
            .clip(MaterialTheme.shapes.medium)
            .clickable(onClick = onClick)
            .padding(horizontal = 12.dp)
            .testTag("library-door-" + label.lowercase().replace(" ", "-")),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(
            painter = painterResource(iconRes),
            contentDescription = null,
            tint = MaterialTheme.colorScheme.primary,
            modifier = Modifier.size(24.dp),
        )
        Spacer(Modifier.width(16.dp))
        Text(
            label,
            style = MaterialTheme.typography.bodyLarge,
            modifier = Modifier.weight(1f),
        )
        Text(
            count.toString(),
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Spacer(Modifier.width(8.dp))
        Icon(
            painter = painterResource(R.drawable.ic_action_chevron_right),
            contentDescription = "Open $label",
            tint = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.size(24.dp),
        )
    }
}

/**
 * Audit Q13 (Dec 2026): the stats row — three numbers in one card, each a
 * big value over a small label. Saved and downloaded are counts from the
 * state; watched is the formatted hours string (see [formatWatchedHours]).
 * The test tag is the section, so a test can find the row without depending
 * on the numbers.
 */
@Composable
private fun DashboardStatsRow(
    saved: Int,
    downloaded: Int,
    watched: String,
) {
    Card(
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant),
        modifier = Modifier
            .fillMaxWidth()
            .testTag("dashboard-stats"),
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(16.dp),
        ) {
            DashboardStat(value = saved.toString(), label = "Saved", modifier = Modifier.weight(1f))
            DashboardStat(value = downloaded.toString(), label = "Downloaded", modifier = Modifier.weight(1f))
            DashboardStat(value = watched, label = "Watched", modifier = Modifier.weight(1f))
        }
    }
}

/** One stat cell: a big value over a small label, centred in its third. */
@Composable
private fun DashboardStat(
    value: String,
    label: String,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier = modifier,
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        Text(
            value,
            style = MaterialTheme.typography.titleLarge,
            fontWeight = FontWeight.Bold,
        )
        Text(
            label,
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

/**
 * Audit Q13 (Dec 2026): the "hours watched" stat as a short string — whole
 * hours once an hour is reached ("3h"), whole minutes below it ("45m").
 * Pure, so the rule is assertable without a layout.
 */
internal fun formatWatchedHours(watchedMs: Long): String {
    val hours = watchedMs / 3_600_000L
    if (hours >= 1) return "${hours}h"
    return "${watchedMs / 60_000L}m"
}
