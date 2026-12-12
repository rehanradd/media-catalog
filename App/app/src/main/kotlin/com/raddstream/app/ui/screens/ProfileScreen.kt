package com.raddstream.app.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.compose.runtime.collectAsState
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import com.raddstream.app.R
import com.raddstream.app.viewmodel.AccountOverviewUiState
import com.raddstream.app.viewmodel.AccountViewModel
import com.raddstream.app.ui.components.EmptyState
import com.raddstream.app.ui.components.ErrorState
import com.raddstream.app.ui.components.ProfileSkeleton
import com.raddstream.app.ui.theme.PressHaptics
import com.raddstream.app.ui.theme.pressScale
import com.raddstream.app.ui.theme.RaddTokens

/**
 * The profile: what this account is, on the catalog's own record. Session
 * 123: the app had no profile screen — the account existed only as an account
 * code in Settings and a trial countdown. This screen shows the membership
 * and the dates the catalog recorded, and nothing the catalog did not say:
 * no name, no phone, no invented identity. (The streak and coin balance
 * lived here until coins and daily check-in were removed 2026-11-17.)
 * Signing out drops the code on this device and tells the catalog to revoke
 * it, so the account cannot be reopened from a copy of the code.
 *
 * P0-1 (audit B-1/C-1): Profile is the hub tab ("You") — avatar + account,
 * VIP, Downloads, My List, Watch history, Settings, Help, Kids Lock,
 * Browse Titles. Settings is a
 * push destination from here, not a tab. The old account screen is the
 * hub's account section (same membership line, same dates, same sign-out),
 * with the hub rows below it — the Dashboard stays a push destination
 * behind "Open dashboard".
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ProfileScreen(
    onBackClick: () -> Unit,
    onOpenDashboard: () -> Unit,
    onOpenVipUpgrade: () -> Unit = {},
    onOpenDownloads: () -> Unit = {},
    onOpenMyList: () -> Unit = {},
    onOpenWatchHistory: () -> Unit = {},
    onOpenSettings: () -> Unit = {},
    onOpenHelp: () -> Unit = {},
    onOpenKidsLock: () -> Unit = {},
    onOpenBrowseTitles: () -> Unit = {},
    /**
     * True when this screen is showing as a bottom tab: a tab root has no
     * back arrow. Pushed from Settings or Dashboard it keeps the arrow.
     */
    isTab: Boolean = false,
    /**
     * Kids mode: the Downloads and VIP rows leave the hub — a kid's
     * downloads are unfiltered, and VIP is commerce.
     */
    kidsMode: Boolean = false,
    viewModel: AccountViewModel = hiltViewModel(),
) {
    val state by viewModel.uiState.collectAsState()
    ProfileContent(
        state = state,
        onBackClick = onBackClick,
        onOpenDashboard = onOpenDashboard,
        onOpenVipUpgrade = onOpenVipUpgrade,
        onOpenDownloads = onOpenDownloads,
        onOpenMyList = onOpenMyList,
        onOpenWatchHistory = onOpenWatchHistory,
        onOpenSettings = onOpenSettings,
        onOpenHelp = onOpenHelp,
        onOpenKidsLock = onOpenKidsLock,
        onOpenBrowseTitles = onOpenBrowseTitles,
        isTab = isTab,
        kidsMode = kidsMode,
        onSignOut = { viewModel.signOut() },
        onRetryLoad = { viewModel.refresh() },
    )
}

/**
 * The profile's body, split from the screen so tests can render it with a
 * fake state (the Home pattern: HomeScreen + HomeContent). Gate OFF means
 * every viewer is premium, so the membership line says so.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ProfileContent(
    state: AccountOverviewUiState,
    onBackClick: () -> Unit,
    onOpenDashboard: () -> Unit,
    onSignOut: () -> Unit,
    onOpenVipUpgrade: () -> Unit = {},
    onOpenDownloads: () -> Unit = {},
    onOpenMyList: () -> Unit = {},
    onOpenWatchHistory: () -> Unit = {},
    onOpenSettings: () -> Unit = {},
    onOpenHelp: () -> Unit = {},
    onOpenKidsLock: () -> Unit = {},
    onOpenBrowseTitles: () -> Unit = {},
    isTab: Boolean = false,
    kidsMode: Boolean = false,
    /**
     * Retry for a failed profile load — the ViewModel's [AccountViewModel.refresh],
     * which re-reads the entitlement + account info and clears the error on success.
     * Wired by [ProfileScreen]; tests pass their own flag.
     */
    onRetryLoad: () -> Unit = {},
) {
    // ST-2 (Dec 2026): sign-out asks first here too — the code was
    // shown once and is unrecoverable, so an accidental tap must not
    // strand the account. Same shape as Settings' confirm.
    var showSignOutConfirm by remember { mutableStateOf(false) }
    if (showSignOutConfirm) {
        AlertDialog(
            onDismissRequest = { showSignOutConfirm = false },
            title = { Text("Sign out?") },
            text = {
                Text(
                    "Your saved list and kept files stay on this device. " +
                        "Make sure you have saved your account code first — " +
                        "it was shown only once, and without it you can't sign back in.",
                )
            },
            confirmButton = {
                Button(
                    modifier = Modifier.heightIn(min = 48.dp),
                    onClick = {
                        showSignOutConfirm = false
                        onSignOut()
                    },
                ) {
                    Text("Yes, sign out")
                }
            },
            dismissButton = {
                TextButton(
                    onClick = { showSignOutConfirm = false },
                    modifier = Modifier.heightIn(min = 48.dp),
                ) {
                    Text("Stay signed in")
                }
            },
        )
    }
    Scaffold(
        containerColor = MaterialTheme.colorScheme.background,
        topBar = {
            TopAppBar(
                title = { Text("Your profile") },
                navigationIcon = {
                    // P0-1: a tab root has no back arrow; a pushed Profile
                    // (from Settings or Dashboard) keeps it.
                    if (!isTab) {
                        IconButton(onClick = onBackClick) {
                            Icon(painterResource(R.drawable.ic_action_arrow_left), contentDescription = "Back")
                        }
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
                .padding(start = 16.dp, end = 16.dp, top = 16.dp, bottom = 32.dp), // Revyl 3424: Sign out clear of bottom nav
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            // Rerate 10 (Nov 2026): the profile had no empty/failure renders —
            // loading was a bare text line, a failed load a bare error line
            // at the bottom, and the signed-out state a bare line too. The
            // three states now use the app's shared renders, in the same
            // shape as Live TV (Audit #13): the error owns the screen only
            // when there is nothing to show — a signed-in profile keeps its
            // card and the failure stays a stale-data notice at the bottom
            // (the ViewModel's copy already says "showing what was last
            // read"). All three renders are fillScreen = false: this Column
            // scrolls, and a fillMaxSize state inside it would size to the
            // whole scroll height — the hub rows below stay reachable.
            when {
                state.isLoading && !state.signedIn -> {
                    // UI2027: a skeleton in the profile's own shape, not a
                    // lone spinner — the wait reads as content on its way.
                    ProfileSkeleton(modifier = Modifier.fillMaxWidth())
                }
                state.loadError != null && !state.signedIn -> {
                    ErrorState(
                        title = "Couldn't load your profile",
                        message = state.loadError ?: "Could not load your profile.",
                        onRetry = onRetryLoad,
                        secondaryLabel = "Open Settings",
                        onSecondary = onOpenSettings,
                        secondaryHint = "Your account lives in Settings — check the server address there.",
                        fillScreen = false,
                    )
                }
                !state.signedIn -> {
                    EmptyState(
                        title = "No account yet",
                        message = "Sign in from Settings to see your membership and dates.",
                        icon = {
                            Icon(
                                painter = painterResource(R.drawable.ic_action_user),
                                contentDescription = null,
                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.size(40.dp),
                            )
                        },
                        action = {
                            Button(
                                shape = RaddTokens.Shape.Pill,
                                onClick = onOpenSettings,
                                modifier = Modifier.heightIn(min = 48.dp),
                            ) { Text("Open Settings") }
                        },
                        fillScreen = false,
                    )
                }
                else -> {
                Card(
                    colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            // P0-1: the hub's avatar — the account has no
                            // name or photo, so the mark is a person glyph
                            // on the primary container, never an invented
                            // initial or picture.
                            Box(
                                modifier = Modifier
                                    .size(56.dp)
                                    .clip(CircleShape)
                                    .background(MaterialTheme.colorScheme.primaryContainer),
                                contentAlignment = Alignment.Center,
                            ) {
                                Icon(
                                    painter = painterResource(R.drawable.ic_action_user),
                                    contentDescription = null,
                                    tint = MaterialTheme.colorScheme.onPrimaryContainer,
                                    modifier = Modifier.size(28.dp),
                                )
                            }
                            Spacer(Modifier.width(16.dp))
                            Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                Text(
                                    // Free launch: gate OFF means every viewer is
                                    // premium, so the line says Premium, not Free.
                                    if (!state.paywallVisible) "Premium member"
                                    else if (state.isVip) "VIP member" else "Free account",
                                    style = MaterialTheme.typography.headlineSmall,
                                    fontWeight = FontWeight.Bold,
                                )
                                state.createdAt?.let { created ->
                                    Text(
                                        "Account created: ${formatAccountDay(created)}.",
                                        style = MaterialTheme.typography.bodyMedium,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    )
                                }
                                state.lastSeenAt?.let { seen ->
                                    Text(
                                        "Last opened: ${formatAccountDay(seen)}.",
                                        style = MaterialTheme.typography.bodyMedium,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    )
                                }
                                // ST-4 (Dec 2026): the label finally has a
                                // reader. The Settings field promises it is
                                // "shown on this device only… tell your own
                                // account apart" — this is where it shows.
                                if (state.accountLabel.isNotBlank()) {
                                    Text(
                                        "Your label for this account: ${state.accountLabel}",
                                        style = MaterialTheme.typography.bodyMedium,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    )
                                }
                            }
                        }
                        Text(
                            "Private by design — no name, phone or location, just a code.",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
                }
            }
            // P0-1: the hub rows — every secondary destination lives one
            // push deep from here, never in the tab bar. VIP hides while
            // the quality gate is OFF (nothing to sell — same rule as
            // Settings' VIP card); Downloads and VIP hide in kids mode.
            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                // Audit Q18 (Dec 2026): the Dashboard door is always
                // there — its stats and Continue Watching are local
                // data, so a guest gets the same door as a signed-in
                // viewer (the Dashboard itself already renders for
                // guests). Sign-out stays signed-in-only below.
                ProfileHubRow(
                    label = "Open dashboard",
                    iconRes = R.drawable.ic_action_dashboard,
                    onClick = onOpenDashboard,
                )
                if (state.paywallVisible && !kidsMode) {
                    ProfileHubRow(
                        label = "VIP",
                        iconRes = R.drawable.ic_action_award,
                        onClick = onOpenVipUpgrade,
                    )
                }
                if (!kidsMode) {
                    ProfileHubRow(
                        label = "Downloads",
                        iconRes = R.drawable.ic_action_download,
                        onClick = onOpenDownloads,
                    )
                }
                // Audit Q12 (Dec 2026): the saved list gets a door on the
                // hub, not only inside Dashboard — same row pattern as
                // Downloads / Watch history, with the live count from the
                // same AccountOverviewUiState the Dashboard's Library door
                // reads. A count of 0 reads as an empty list, not a broken
                // one — the door is always there.
                ProfileHubRow(
                    label = "My List",
                    iconRes = R.drawable.ic_tab_my_list,
                    onClick = onOpenMyList,
                    count = state.myList.size,
                )
                ProfileHubRow(
                    label = "Watch history",
                    iconRes = R.drawable.ic_action_history,
                    onClick = onOpenWatchHistory,
                )
                ProfileHubRow(
                    label = "Settings",
                    iconRes = R.drawable.ic_tab_settings,
                    onClick = onOpenSettings,
                )
                ProfileHubRow(
                    label = "Help",
                    iconRes = R.drawable.ic_action_info,
                    onClick = onOpenHelp,
                )
                ProfileHubRow(
                    label = "Kids Lock",
                    iconRes = R.drawable.ic_action_lock,
                    onClick = onOpenKidsLock,
                )
                // Audit Q13 (Dec 2026): the hub's bottom door — back to the
                // catalog. Q12's My List row shrank the void; this fills
                // what remains with a way out, not a version line (the
                // version already lives in Settings' About group).
                ProfileHubRow(
                    label = stringResource(R.string.mylist_browse_titles),
                    iconRes = R.drawable.ic_tab_home,
                    onClick = onOpenBrowseTitles,
                )
            }
            if (state.signedIn) {
                // ST-2 (Dec 2026): the tap only opens the confirm —
                // the dialog above does the signing out.
                // UI review 12 Dec 2026 (Gemini + own): sign-out is a
                // destructive exit, not the primary action — outlined,
                // not solid brand jade, so it never reads as "tap me".
                OutlinedButton(
                    shape = RaddTokens.Shape.Pill,
                    onClick = { showSignOutConfirm = true },
                    // UI2027: the sign-out tap target is 48dp, not the
                    // 40dp Button default — every tap target is 48dp min.
                    modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                ) {
                    Text("Sign out")
                }
            }
            // Signed in with a failed refresh: the card above already shows
            // the last good values, so the failure stays a one-line
            // stale-data notice — never a second full error state (the
            // !signedIn error branch owns that shape above).
            if (state.signedIn) {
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
}

/** One hub row: a leading house icon, a label, an optional live count, and a chevron — 56 dp min, full-width tap. The count (when present) reads bodyMedium onSurfaceVariant, the Dashboard LibraryDoorRow pattern. UI2027: the shared press feedback (scale + haptic) on the same source the row's clickable owns, so a tap reads as a tap. */
@Composable
private fun ProfileHubRow(
    label: String,
    iconRes: Int,
    onClick: () -> Unit,
    count: Int? = null,
) {
    val pressSource = remember { MutableInteractionSource() }
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .height(56.dp)
            .clip(MaterialTheme.shapes.medium)
            .clickable(interactionSource = pressSource, onClick = onClick)
            .pressScale(pressSource)
            .padding(horizontal = 12.dp),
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
        if (count != null) {
            Text(
                count.toString(),
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Spacer(Modifier.width(8.dp))
        }
        Icon(
            painter = painterResource(R.drawable.ic_action_chevron_right),
            contentDescription = null,
            tint = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.size(24.dp),
        )
    }
    PressHaptics(pressSource)
}

/** An epoch-seconds date as "d MMM yyyy" — the account dates on the profile. */
private fun formatAccountDay(epochSeconds: Double): String {
    if (epochSeconds <= 0.0) return ""
    return SimpleDateFormat("d MMM yyyy", Locale.getDefault())
        .format(Date((epochSeconds * 1_000).toLong()))
}
