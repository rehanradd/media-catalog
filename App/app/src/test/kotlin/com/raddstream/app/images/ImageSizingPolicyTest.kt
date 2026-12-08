package com.raddstream.app.images

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The pure half of the image pipeline: the enum-name width table (delegated to
 * [com.raddstream.app.viewmodel.UserPreferences.posterMaxWidthPx]) and the metered-data gate.
 * Asserted without Android or Coil because these are exactly the two decisions a decoration used to
 * pretend to make — so they are the two a reviewer can no longer hand-wave past on a device.
 */
class ImageSizingPolicyTest {

    @Test
    fun `a stored quality name maps to the width the settings row promises`() {
        assertEquals(640, ImageSizingPolicy.widthPxFor("HIGH", mobileDataAllowed = false))
        assertEquals(400, ImageSizingPolicy.widthPxFor("MEDIUM", mobileDataAllowed = true))
        assertEquals(240, ImageSizingPolicy.widthPxFor("LOW", mobileDataAllowed = true))
        // An explicit choice is the same size on either network: the mobile-data switch decides
        // whether a poster loads at all, never how big a quality the viewer already picked is.
        assertEquals(240, ImageSizingPolicy.widthPxFor("LOW", mobileDataAllowed = false))
    }

    @Test
    fun `auto picks the smaller width only once mobile data is permitted`() {
        // AUTO is the fresh-install default and must stay Wi-Fi-sized when the switch is off...
        assertEquals(640, ImageSizingPolicy.widthPxFor("AUTO", mobileDataAllowed = false))
        // ...and step down to the conservative size once the viewer opts into metered loading.
        assertEquals(400, ImageSizingPolicy.widthPxFor("AUTO", mobileDataAllowed = true))
    }

    @Test
    fun `an unrecognised quality name falls back to the auto default, never a crash`() {
        assertEquals(640, ImageSizingPolicy.widthPxFor("ULTRA_4K", mobileDataAllowed = false))
    }

    @Test
    fun `metered without permission is the only case that skips the request`() {
        // Metered + not allowed -> skip. This is the whole point of the switch.
        assertFalse(ImageSizingPolicy.decide(240, imagesAllowedOnMobileData = false, metered = true).shouldLoad)
        // Wi-Fi -> always load, so the default install is never blocked (what it renders today).
        assertTrue(ImageSizingPolicy.decide(240, imagesAllowedOnMobileData = false, metered = false).shouldLoad)
        // Metered but the viewer opted in -> load.
        assertTrue(ImageSizingPolicy.decide(640, imagesAllowedOnMobileData = true, metered = true).shouldLoad)
    }

    @Test
    fun `the decision carries the chosen width through to the request`() {
        assertEquals(240, ImageSizingPolicy.decide(240, imagesAllowedOnMobileData = false, metered = true).widthPx)
    }

    @Test
    fun `shouldLoad is the gate on its own`() {
        assertFalse(ImageSizingPolicy.shouldLoad(imagesAllowedOnMobileData = false, metered = true))
        assertTrue(ImageSizingPolicy.shouldLoad(imagesAllowedOnMobileData = false, metered = false))
        assertTrue(ImageSizingPolicy.shouldLoad(imagesAllowedOnMobileData = true, metered = true))
        assertTrue(ImageSizingPolicy.shouldLoad(imagesAllowedOnMobileData = true, metered = false))
    }

    @Test
    fun `data saver drops posters to the low width on a metered connection`() {
        // Metered + Data Saver on -> the LOW width, whatever the quality row asked for.
        assertEquals(240, ImageSizingPolicy.decide(640, imagesAllowedOnMobileData = true, metered = true, dataSaver = true).widthPx)
        assertEquals(240, ImageSizingPolicy.decide(400, imagesAllowedOnMobileData = true, metered = true, dataSaver = true).widthPx)
        // Wi-Fi -> the quality row's width stands, even with Data Saver on.
        assertEquals(640, ImageSizingPolicy.decide(640, imagesAllowedOnMobileData = true, metered = false, dataSaver = true).widthPx)
        // Data Saver off -> the quality row's width stands, even on a metered connection.
        assertEquals(640, ImageSizingPolicy.decide(640, imagesAllowedOnMobileData = true, metered = true, dataSaver = false).widthPx)
    }

    @Test
    fun `data saver shrinks posters but never blocks them`() {
        // The load gate is the mobile-data switch's job, not Data Saver's: a
        // metered connection with Data Saver on still loads when the viewer opted in...
        assertTrue(ImageSizingPolicy.decide(640, imagesAllowedOnMobileData = true, metered = true, dataSaver = true).shouldLoad)
        // ...and still skips when the viewer never opted in.
        assertFalse(ImageSizingPolicy.decide(640, imagesAllowedOnMobileData = false, metered = true, dataSaver = true).shouldLoad)
    }

    // Speed audit S-7 (Dec 2026): per-surface sizing — the request size
    // comes from the surface, and the quality cap still governs
    // poster-class art only.

    @Test
    fun `rail asks for 360 wide and is capped by the quality row`() {
        // HIGH (640): the rail target stands — 360x540, not a 640 square.
        val high = ImageSizingPolicy.decideForSurface(ImageSurface.Rail, 640, imagesAllowedOnMobileData = false, metered = false)
        assertEquals(360, high.widthPx)
        assertEquals(540, high.heightPx)
        assertTrue(high.shouldLoad)
        // MEDIUM (400): the rail target still stands — 360 is under the cap.
        val medium = ImageSizingPolicy.decideForSurface(ImageSurface.Rail, 400, imagesAllowedOnMobileData = false, metered = false)
        assertEquals(360, medium.widthPx)
        assertEquals(540, medium.heightPx)
        // LOW (240): the cap wins — the rail shrinks to 240x360, keeping 2:3.
        val low = ImageSizingPolicy.decideForSurface(ImageSurface.Rail, 240, imagesAllowedOnMobileData = false, metered = false)
        assertEquals(240, low.widthPx)
        assertEquals(360, low.heightPx)
    }

    @Test
    fun `detail poster asks for 720x1080 on every quality tier`() {
        // Focal art, like the hero: its 720 px target sits above the
        // 640 px quality ceiling, so capping it would leave the detail
        // poster exactly where it is today — the defect this fix removes.
        for (qualityWidth in listOf(640, 400, 240)) {
            val poster = ImageSizingPolicy.decideForSurface(ImageSurface.DetailPoster, qualityWidth, imagesAllowedOnMobileData = false, metered = false)
            assertEquals(720, poster.widthPx)
            assertEquals(1080, poster.heightPx)
            assertTrue(poster.shouldLoad)
        }
    }

    @Test
    fun `hero asks for 1080x608 on every quality tier, never a square`() {
        // A backdrop is not a poster: the quality cap never shrinks it,
        // so the hero is never the blurry 640 px square it used to be.
        // LOW included — the cap governs posters, not backdrops.
        for (qualityWidth in listOf(640, 400, 240)) {
            val hero = ImageSizingPolicy.decideForSurface(ImageSurface.Hero, qualityWidth, imagesAllowedOnMobileData = false, metered = false)
            assertEquals(1080, hero.widthPx)
            assertEquals(608, hero.heightPx)
            assertTrue(hero.shouldLoad)
        }
    }

    @Test
    fun `stills and thumbs ask for their slot size, capped by quality`() {
        val still = ImageSizingPolicy.decideForSurface(ImageSurface.Still, 640, imagesAllowedOnMobileData = false, metered = false)
        assertEquals(360, still.widthPx)
        assertEquals(203, still.heightPx)
        val thumb = ImageSizingPolicy.decideForSurface(ImageSurface.Thumb, 640, imagesAllowedOnMobileData = false, metered = false)
        assertEquals(240, thumb.widthPx)
        assertEquals(360, thumb.heightPx)
    }

    @Test
    fun `data saver shrinks every surface including the hero on metered data`() {
        val hero = ImageSizingPolicy.decideForSurface(ImageSurface.Hero, 640, imagesAllowedOnMobileData = true, metered = true, dataSaver = true)
        assertEquals(240, hero.widthPx)
        assertEquals(135, hero.heightPx)
        assertTrue(hero.shouldLoad)
        // The detail poster shrinks the same way.
        val poster = ImageSizingPolicy.decideForSurface(ImageSurface.DetailPoster, 640, imagesAllowedOnMobileData = true, metered = true, dataSaver = true)
        assertEquals(240, poster.widthPx)
        assertEquals(360, poster.heightPx)
        // Wi-Fi: Data Saver changes nothing, even for the hero.
        val wifi = ImageSizingPolicy.decideForSurface(ImageSurface.Hero, 640, imagesAllowedOnMobileData = true, metered = false, dataSaver = true)
        assertEquals(1080, wifi.widthPx)
    }

    @Test
    fun `the metered gate still applies per surface`() {
        val hero = ImageSizingPolicy.decideForSurface(ImageSurface.Hero, 640, imagesAllowedOnMobileData = false, metered = true)
        assertFalse(hero.shouldLoad)
        val rail = ImageSizingPolicy.decideForSurface(ImageSurface.Rail, 640, imagesAllowedOnMobileData = false, metered = true)
        assertFalse(rail.shouldLoad)
    }
}
