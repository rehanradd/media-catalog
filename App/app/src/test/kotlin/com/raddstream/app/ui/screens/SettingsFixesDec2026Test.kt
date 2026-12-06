package com.raddstream.app.ui.screens

import androidx.compose.ui.test.assertDoesNotExist
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.raddstream.app.ui.navigation.Screen
import com.raddstream.app.ui.theme.RaddStreamTheme
import com.raddstream.app.viewmodel.AccountOverviewUiState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * Settings fix lane (Dec 2026, sweep §6): the confirm dialogs and the
 * account-label reader. ST-1's history confirm lives in
 * SubScreensMockupTest, ST-3's always-on doors in SettingsMockupTest,
 * ST-6's always-on "Your profile" in DashboardPaywallTest, ST-7's mail
 * failure callback in SettingsMockupTest. This file pins what is left:
 * the sign-out confirm (ST-2), the label showing on Profile (ST-4), and
 * the Kids Lock deep-link route (ST-5). Runs on the JVM under Robolectric.
 */
@RunWith(RobolectricTestRunner::class)
class SettingsFixesDec2026Test {

    @get:Rule
    val compose = createComposeRule()

    private val signedIn = AccountOverviewUiState(
        signedIn = true,
        isVip = false,
        paywallVisible = true,
    )

    private fun setProfile(state: AccountOverviewUiState, onSignOut: () -> Unit) {
        compose.setContent {
            RaddStreamTheme {
                ProfileContent(
                    state = state,
                    onBackClick = {},
                    onOpenDashboard = {},
                    onSignOut = onSignOut,
                )
            }
        }
    }

    @Test
    fun signOutAsksFirstAndOnlyConfirmsOnConfirm() {
        var signedOut = false
        setProfile(signedIn) { signedOut = true }
        // The tap alone signs out nothing — the dialog does the asking.
        compose.onNodeWithText("Sign out").performScrollTo().performClick()
        assertFalse(signedOut)
        compose.onNodeWithText("Sign out?").assertIsDisplayed()
        compose.onNodeWithText("it was shown only once", substring = true).assertIsDisplayed()
        compose.onNodeWithText("Yes, sign out").performClick()
        assertTrue(signedOut)
    }

    @Test
    fun signOutCancelKeepsTheAccount() {
        var signedOut = false
        setProfile(signedIn) { signedOut = true }
        compose.onNodeWithText("Sign out").performScrollTo().performClick()
        compose.onNodeWithText("Stay signed in").performClick()
        assertFalse(signedOut)
        compose.onNodeWithText("Sign out?").assertDoesNotExist()
    }

    @Test
    fun accountLabelShowsOnProfileWhenSet() {
        // ST-4: the label finally has a reader — the Settings field
        // promises it is shown on this device, and here it is.
        setProfile(signedIn.copy(accountLabel = "Mum's phone")) {}
        compose.onNodeWithText("Your label for this account: Mum's phone")
            .performScrollTo().assertIsDisplayed()
    }

    @Test
    fun accountLabelShowsNothingWhenBlank() {
        setProfile(signedIn.copy(accountLabel = "")) {}
        compose.onNodeWithText("Your label for this account", substring = true)
            .assertDoesNotExist()
    }

    @Test
    fun kidsLockRouteLandsOnTheKidsLockCard() {
        // ST-5: Profile's Kids Lock row builds the deep link to the
        // Kids Lock card, not the bare Settings route.
        assertEquals(
            "settings?scrollTo=kids_lock",
            Screen.Settings.createRoute(Screen.Settings.SCROLL_TO_KIDS_LOCK),
        )
        assertEquals("kids_lock", Screen.Settings.SCROLL_TO_KIDS_LOCK)
    }
}
