package com.raddstream.app.ui.screens

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.raddstream.app.player.HandoffWhy
import com.raddstream.app.ui.theme.RaddStreamTheme
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * Screenshot pass 3, issue 7 (30 Nov 2026): the player timeout dialog's
 * "Back to details" link did not navigate on the device — only the
 * player's back arrow did. The two call the same function
 * (`navController.popBackStack()` via `onBackClick`), so the wiring is
 * pinned here instead of in the dialog: the card shows the action
 * second (right after Retry, above the alternates, so it is reachable
 * on a short landscape screen), and tapping it fires the callback.
 */
@RunWith(RobolectricTestRunner::class)
class PlayerGiveUpCardTest {

    @get:Rule
    val compose = createComposeRule()

    private var backToDetailsFired = false

    private fun card() {
        backToDetailsFired = false
        compose.setContent {
            RaddStreamTheme {
                GiveUpCard(
                    message = "The video is taking a while to start.",
                    why = HandoffWhy.START_TIMEOUT,
                    onRetry = {},
                    onExternal = {},
                    onDismiss = {},
                    onBackToDetails = { backToDetailsFired = true },
                    onTryAnother = {},
                )
            }
        }
    }

    @Test
    fun backToDetailsIsDisplayedAndFiresItsCallback() {
        card()
        compose.onNodeWithText("Back to details").assertIsDisplayed()
        compose.onNodeWithText("Back to details").performClick()
        assertTrue("Tapping Back to details must fire onBackToDetails", backToDetailsFired)
    }

    @Test
    fun backToDetailsSitsSecondAfterRetry() {
        card()
        val retryTop = compose.onNodeWithText("Retry").fetchSemanticsNode().boundsInRoot.top
        val backTop = compose.onNodeWithText("Back to details").fetchSemanticsNode().boundsInRoot.top
        val anotherTop = compose.onNodeWithText("Try another version").fetchSemanticsNode().boundsInRoot.top
        assertTrue("Back to details must sit below Retry", backTop > retryTop)
        assertTrue("Back to details must sit above Try another version", backTop < anotherTop)
    }
}
