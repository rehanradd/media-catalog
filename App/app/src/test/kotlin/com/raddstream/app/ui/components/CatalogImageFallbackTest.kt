package com.raddstream.app.ui.components

import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import com.raddstream.app.ui.theme.RaddStreamTheme
import org.junit.Rule
import org.junit.Test
import android.graphics.Bitmap
import android.graphics.Color
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * Robo run 6: a gated Detail poster showed as a flat dark surfaceVariant
 * rectangle (image contrast 1.33) — the null model left the box blank behind
 * the shimmer, because a request that was never made still rendered the
 * loading state. A request that was never made now renders the branded
 * fallback (mark + title) instead, so the poster area always has visible
 * content. The shimmer is a loading state only, and nothing is loading.
 */
@RunWith(RobolectricTestRunner::class)
class CatalogImageFallbackTest {

    @get:Rule
    val compose = createComposeRule()

    // Frame-audit H2 (29 Nov 2026): white-background logo art must never
    // render as a poster — the sampler flags a near-white field so the
    // slot falls back to the dark branded placeholder.
    // Video audit issue 27 (Nov 2026), reconciled with frame-audit H1
    // (29 Nov 2026): a backdrop filed as a poster is NEVER centre-cropped
    // into unreadable text. The decision is pure — a 16:9 backdrop in a
    // 2:3 slot routes to Fit over a blurred fill; a portrait poster still
    // crops to fill. These tests pin the boundary: the "Minions &
    // Monsters" → "ons sters" fragment must be impossible by construction.
    @Test
    fun wideBackdropInPosterSlotIsFitNotCrop() {
        // 16:9 backdrop in a 2:3 slot — the audit's case.
        assertTrue(isWideArtForSlot(1920, 1080, 2f / 3f))
    }

    @Test
    fun portraitPosterInPosterSlotIsCrop() {
        // A true 2:3 poster fills by centre-crop — the H1 rule stands.
        assertFalse(isWideArtForSlot(600, 900, 2f / 3f))
    }

    @Test
    fun squareArtInPosterSlotIsFit() {
        // Square art cropped to 2:3 would lose a third of its width.
        assertTrue(isWideArtForSlot(800, 800, 2f / 3f))
    }

    @Test
    fun slightlyWideArtInPosterSlotIsCrop() {
        // Within the 20% band the crop is safe — no fragment.
        assertFalse(isWideArtForSlot(700, 900, 2f / 3f))
    }

    @Test
    fun tallBannerInPosterSlotIsFit() {
        assertTrue(isWideArtForSlot(600, 1600, 2f / 3f))
    }

    @Test
    fun blurredFillBitmapDownscalesToThirtyTwoWide() {
        val bitmap = Bitmap.createBitmap(1920, 1080, Bitmap.Config.ARGB_8888)
        val fill = blurredFillBitmap(bitmap, 2f / 3f)
        assertEquals(32, fill.width)
        assertEquals(48, fill.height)
    }

    @Test
    fun allWhiteBitmapIsWhiteLogoArt() {
        val bitmap = Bitmap.createBitmap(100, 100, Bitmap.Config.ARGB_8888)
        bitmap.eraseColor(Color.WHITE)
        assertTrue(isWhiteLogoArt(bitmap))
    }

    @Test
    fun darkBitmapIsNotWhiteLogoArt() {
        val bitmap = Bitmap.createBitmap(100, 100, Bitmap.Config.ARGB_8888)
        bitmap.eraseColor(Color.BLACK)
        assertFalse(isWhiteLogoArt(bitmap))
    }

    @Test
    fun halfWhiteBitmapIsNotWhiteLogoArt() {
        // 50% white is below the 70% field threshold — a real poster
        // with a bright half must still render.
        val bitmap = Bitmap.createBitmap(100, 100, Bitmap.Config.ARGB_8888)
        bitmap.eraseColor(Color.WHITE)
        for (x in 0 until 50) {
            for (y in 0 until 100) bitmap.setPixel(x, y, Color.BLACK)
        }
        assertFalse(isWhiteLogoArt(bitmap))
    }

    // Chunk-0 launch crash (29 Nov 2026): Coil 3 decodes hardware bitmaps
    // by default, and getPixel on one throws IllegalStateException on the
    // main thread — the process died the moment the first rail poster
    // decoded in a PosterCard. A hardware bitmap is never sampled: it
    // reads as "not white-logo art", so the poster renders. The copy()
    // below is how a hardware bitmap is made in a unit test — createBitmap
    // with HARDWARE refuses a mutable bitmap, but an immutable copy is
    // allowed, exactly like Coil's decoded result. On the old code this
    // test ERRORED (the throw), it did not just fail an assertion.
    @Test
    fun hardwareBitmapIsNotWhiteLogoArt() {
        val source = Bitmap.createBitmap(100, 100, Bitmap.Config.ARGB_8888)
        source.eraseColor(Color.WHITE)
        val hardware = requireNotNull(source.copy(Bitmap.Config.HARDWARE, false))
        assertFalse(isWhiteLogoArt(hardware))
    }

    // Revyl 3411 (Dec 2026): the old guard returned a hardware bitmap
    // unchanged, so the "blurred fill" was the full sharp image stretched
    // to the slot — the card rendered as three horizontal bands (The
    // Runner, Insidious, Predator: Badlands, The Love...). A hardware
    // bitmap is copied to software first, then downscaled like any other.
    @Test
    fun hardwareBitmapBlurredFillDownscales() {
        val source = Bitmap.createBitmap(1920, 1080, Bitmap.Config.ARGB_8888)
        val hardware = requireNotNull(source.copy(Bitmap.Config.HARDWARE, false))
        val fill = blurredFillBitmap(hardware, 2f / 3f)
        assertEquals(32, fill.width)
        assertEquals(48, fill.height)
        assertFalse(fill.config == Bitmap.Config.HARDWARE)
    }

    // No recycled-bitmap test here on purpose: under Robolectric,
    // getPixel on a recycled bitmap does NOT throw (it still returns the
    // pixel), so no unit test can pin the try/catch second lock — it is a
    // production-only guard for a real device, where a recycled buffer
    // throws the same way a hardware bitmap does. The two hardware tests
    // above pin the guard that matters (the crash path); the try/catch
    // itself is verified by code review against ArtworkAccent.kt's
    // identical pattern, not by a test that would lie under Robolectric.

    @Test
    fun nullUrlShowsFallbackNotShimmer() {
        compose.setContent {
            RaddStreamTheme {
                CatalogImage(url = null, contentDescription = "Poster", fallbackLabel = "TS")
            }
        }
        // The fallback's initials are visible — the box is not a blank
        // shimmer. (A shimmer renders no text, so this fails on the old
        // code, which showed the shimmer for a null model.)
        compose.onNodeWithText("TS").assertExists()
    }

    @Test
    fun blankUrlShowsFallbackNotShimmer() {
        compose.setContent {
            RaddStreamTheme {
                CatalogImage(url = "   ", contentDescription = "Poster", fallbackLabel = "TS")
            }
        }
        compose.onNodeWithText("TS").assertExists()
    }

    // F6 (Batch A): the fallback carries the full title, not initials — the
    // tile must say which title failed to load.
    @Test
    fun fullTitleShowsInFallback() {
        compose.setContent {
            RaddStreamTheme {
                CatalogImage(url = null, contentDescription = "Poster", fallbackLabel = "The Three Stooges")
            }
        }
        compose.onNodeWithText("The Three Stooges").assertExists()
    }

    // A4-F1: on a large plate the monogram replaces the full label — the
    // name under a 48dp mark overflowed the plate and never painted, so
    // the Row shows mark + two letters and the full name stays out.
    @Test
    fun monogramReplacesFullLabelOnLargePlate() {
        compose.setContent {
            RaddStreamTheme {
                CatalogImage(
                    url = null,
                    contentDescription = "Logo",
                    fallbackLabel = "Discover Pakistan",
                    fallbackLarge = true,
                    monogram = "DP",
                )
            }
        }
        compose.onNodeWithText("DP").assertExists()
        compose.onNodeWithText("Discover Pakistan").assertDoesNotExist()
    }

    // A4-F1: without a monogram the large plate keeps the old mark +
    // full-label column — only the logo plate passes a monogram, so a
    // poster tile that happens to be large still names its title.
    @Test
    fun largePlateWithoutMonogramKeepsFullLabel() {
        compose.setContent {
            RaddStreamTheme {
                CatalogImage(
                    url = null,
                    contentDescription = "Poster",
                    fallbackLabel = "The Three Stooges",
                    fallbackLarge = true,
                )
            }
        }
        compose.onNodeWithText("The Three Stooges").assertExists()
    }
}
