package com.raddstream.app.ui.screens

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import com.raddstream.app.ui.theme.RaddStreamTheme
import com.raddstream.app.viewmodel.AccountOverviewUiState
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * The Profile paywall (2026-11-17, coins removal): the streak line, the
 * coins line and the "Coins and history" door are gone unconditionally.
 * What stays is the membership line — "Free account" / "VIP member" while
 * the quality gate is ON, "Premium member" while it is OFF — and the
 * dashboard and sign-out doors.
 *
 * Rerate 10 (Nov 2026): the profile had no empty/failure renders — loading
 * was a bare text line, a failed load a bare error line, the signed-out
 * state a bare line. The three tests below pin the shared renders
 * (EmptyState / ErrorState / spinner) that replaced them, with the
 * retry and the Settings way out each wired to a callback.
 */
@RunWith(RobolectricTestRunner::class)
class ProfilePaywallTest {

    @get:Rule
    val compose = createComposeRule()

    private val signedIn = AccountOverviewUiState(
        signedIn = true,
        isVip = false,
        paywallVisible = true,
    )

    @Test
    fun paywallLinesShowWhileTheQualityGateIsOnAndCoinsAreGone() {
        compose.setContent {
            RaddStreamTheme {
                ProfileContent(
                    state = signedIn,
                    onBackClick = {},
                    onOpenDashboard = {},
                    onSignOut = {},
                )
            }
        }
        compose.onNodeWithText("Free account").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Open dashboard").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Sign out").performScrollTo().assertIsDisplayed()
        // Removed, not hidden: no streak line, no coins line, no coins door.
        compose.onNodeWithText("Check-in streak: 3 days (best 5).").assertDoesNotExist()
        compose.onNodeWithText("Coins: 25.").assertDoesNotExist()
        compose.onNodeWithText("Coins and history").assertDoesNotExist()
    }

    @Test
    fun paywallLinesHideWhileTheQualityGateIsOff() {
        // Free launch: gate OFF means every viewer is premium — the
        // membership line says Premium member, and the dashboard and
        // sign-out doors stay.
        compose.setContent {
            RaddStreamTheme {
                ProfileContent(
                    state = signedIn.copy(paywallVisible = false),
                    onBackClick = {},
                    onOpenDashboard = {},
                    onSignOut = {},
                )
            }
        }
        compose.onNodeWithText("Free account").assertDoesNotExist()
        compose.onNodeWithText("Check-in streak: 3 days (best 5).").assertDoesNotExist()
        compose.onNodeWithText("Coins: 25.").assertDoesNotExist()
        compose.onNodeWithText("Coins and history").assertDoesNotExist()
        compose.onNodeWithText("Premium member").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Open dashboard").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Sign out").performScrollTo().assertIsDisplayed()
    }

    @Test
    fun signedOutShowsEmptyStateWithOpenSettingsWayOut() {
        // Rerate 10: the signed-out profile is an EmptyState now, not the
        // bare "No account yet — sign in from Settings." line — and the
        // way out is a real button, not a sentence. Audit Q18: the
        // dashboard door stays visible for a guest (the Dashboard is
        // local data); only sign-out stays signed-in-only.
        var settingsOpened = false
        compose.setContent {
            RaddStreamTheme {
                ProfileContent(
                    state = AccountOverviewUiState(),
                    onBackClick = {},
                    onOpenDashboard = {},
                    onSignOut = {},
                    onOpenSettings = { settingsOpened = true },
                )
            }
        }
        compose.onNodeWithText("No account yet").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Open dashboard").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Sign in from Settings to see your membership and dates.")
            .performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Open Settings").performScrollTo().performClick()
        assertTrue(settingsOpened)
        compose.onNodeWithText("No account yet — sign in from Settings.").assertDoesNotExist()
    }

    @Test
    fun loadErrorShowsErrorStateWithRetryAndSettingsWayOut() {
        // Rerate 10: a failed load owns the (empty) screen as an
        // ErrorState — Retry re-reads, "Open Settings" is the way out
        // when the address itself is wrong. The raw error line must not
        // also sit at the bottom (the signed-in stale notice only).
        var retried = false
        var settingsOpened = false
        compose.setContent {
            RaddStreamTheme {
                ProfileContent(
                    state = AccountOverviewUiState(
                        loadError = "Couldn't reach the catalog — showing what was last read.",
                    ),
                    onBackClick = {},
                    onOpenDashboard = {},
                    onSignOut = {},
                    onRetryLoad = { retried = true },
                    onOpenSettings = { settingsOpened = true },
                )
            }
        }
        compose.onNodeWithText("Couldn't load your profile").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Couldn't reach the catalog — showing what was last read.")
            .performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Retry").performScrollTo().performClick()
        assertTrue(retried)
        compose.onNodeWithText("Open Settings").performScrollTo().performClick()
        assertTrue(settingsOpened)
    }

    @Test
    fun loadingShowsSkeletonInsteadOfEmptyState() {
        // Rerate 10: while the profile loads, the skeleton renders —
        // the empty state must not flash underneath it.
        // UI2027: the lone spinner + "Loading your profile…" line is
        // gone — the wait is a skeleton in the profile's own shape.
        compose.setContent {
            RaddStreamTheme {
                ProfileContent(
                    state = AccountOverviewUiState(isLoading = true),
                    onBackClick = {},
                    onOpenDashboard = {},
                    onSignOut = {},
                )
            }
        }
        compose.onNodeWithTag("profileSkeleton").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("No account yet").assertDoesNotExist()
    }
}
