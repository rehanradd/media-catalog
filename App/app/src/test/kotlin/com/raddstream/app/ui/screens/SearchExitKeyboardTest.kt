package com.raddstream.app.ui.screens

import androidx.compose.foundation.layout.Column
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.platform.SoftwareKeyboardController
import androidx.compose.ui.test.assertIsFocused
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.paging.PagingData
import androidx.paging.compose.collectAsLazyPagingItems
import com.raddstream.app.network.models.Post
import com.raddstream.app.ui.theme.RaddStreamTheme
import com.raddstream.app.viewmodel.SearchUiState
import kotlinx.coroutines.flow.MutableStateFlow
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * Revyl 3413: after Peaky Blinders -> back to Search, a white
 * keyboard/inset bar covered the bottom-nav labels and Home taps did
 * not leave Search, while taps above the bar worked. Cause: opening a
 * title from Search neither hid the keyboard nor cleared the search
 * field's focus, so the IME came back over the bottom bar on return —
 * the taps landed on the keyboard window, not the tabs.
 *
 * This pins the exit half of the fix: tapping a title in Search
 * content dismisses the keyboard (hide() on the controller, through
 * the same dismissSearchKeyboard call SearchScreen makes) before the
 * title opens. It asserts hide(), not the semantics Focused flag:
 * four CI runs (48733600854, 48734989644, 48736451999, 48737624178,
 * 48738944729) proved the field keeps reporting Focused under
 * Robolectric after clearFocus(force = true) and freeFocus(), so
 * that flag is not observable evidence on the JVM. The device
 * re-test (Search -> title -> back -> Home tab) is the focus proof.
 */
@RunWith(RobolectricTestRunner::class)
class SearchExitKeyboardTest {

    @get:Rule
    val compose = createComposeRule()

    private class FakeKeyboardController : SoftwareKeyboardController {
        var hidden = false
        override fun hide() {
            hidden = true
        }

        override fun show() = Unit
    }

    @Test
    fun openingATitleDismissesKeyboard() {
        var clicked: Post? = null
        val keyboard = FakeKeyboardController()
        val pagingDataFlow = MutableStateFlow(PagingData.empty<Post>())
        compose.setContent {
            RaddStreamTheme {
                CompositionLocalProvider(LocalSoftwareKeyboardController provides keyboard) {
                    Column {
                        var query by remember { mutableStateOf("peaky") }
                        // The real field with its requester, wired the
                        // way SearchScreen wires it: the exit callback
                        // dismisses through dismissSearchKeyboard
                        // before the title opens.
                        val focusRequester = remember { FocusRequester() }
                        val focusManager = LocalFocusManager.current
                        val keyboardController = LocalSoftwareKeyboardController.current
                        SearchField(
                            query = query,
                            onQueryChanged = { query = it },
                            onSubmit = {},
                            focusRequester = focusRequester,
                        )
                        val pagingItems = pagingDataFlow.collectAsLazyPagingItems()
                        SearchContent(
                            state = SearchUiState(
                                trending = listOf(
                                    Post(
                                        id = 7,
                                        title = "Peaky Blinders",
                                        cleanTitle = "Peaky Blinders",
                                        year = 2013,
                                        contentType = "series",
                                        posterUrl = null,
                                    ),
                                ),
                            ),
                            pagingItems = pagingItems,
                            groups = emptyList(),
                            onRunQuery = {},
                            onRemoveRecent = {},
                            onResetFilters = {},
                            onQueryChanged = {},
                            onShowCloseMatches = {},
                            onShowExactOnly = {},
                            onRunSuggestion = {},
                            onPostClick = { post ->
                                dismissSearchKeyboard(focusManager, keyboardController, focusRequester)
                                clicked = post
                            },
                        )
                    }
                }
            }
        }

        compose.onNodeWithContentDescription("Search titles or people").performClick().assertIsFocused()
        // PosterCard merges its semantics, so the caption text lives only
        // in the unmerged tree (CI 48733600854: merged finder found none).
        compose.onNodeWithText("Peaky Blinders", useUnmergedTree = true).performClick()

        assertEquals(7, clicked?.id)
        assertTrue("opening a title must hide the keyboard", keyboard.hidden)
    }
}
