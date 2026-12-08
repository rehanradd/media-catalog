package com.raddstream.app.images

import com.raddstream.app.viewmodel.ImageQuality
import com.raddstream.app.viewmodel.UserPreferences

/**
 * The whole image-sizing decision as one immutable value, so every poster in the app answers
 * the same two questions the same way — "how wide may I be" and "may I load on this network" —
 * read from Home, Browse, Search, My List and the detail header without re-deriving per screen.
 *
 * [posterMaxWidthPx] is the pixel cap the Settings "Image quality" row promises. It is computed
 * once from the stored enum name by [ImageSizingPolicy.widthPxFor] and nothing else may invent a
 * width. [imagesAllowedOnMobileData] is the persisted mirror of the mobile-data switch: standing
 * permission to move poster bytes when the connection is metered.
 */
data class ImageSizing(
    val posterMaxWidthPx: Int,
    val imagesAllowedOnMobileData: Boolean,
    /** Data Saver mode (Dec 2026): whether Data Saver is on — on a metered connection it drops posters to the LOW width. */
    val dataSaver: Boolean = false,
)

/** The answer a Coil call site acts on: the width and height to request, and whether to bother at all. */
data class ImageRequestDecision(
    val widthPx: Int,
    val shouldLoad: Boolean,
    /** The decode height for the request — the width for a square request, the slot's height otherwise. */
    val heightPx: Int = widthPx,
)

/**
 * The surfaces a catalog image can paint into, each with the pixel size the slot actually needs.
 *
 * Speed audit S-7 (Dec 2026): every surface used to request one square 640 px image — rail cards
 * (~350 px wide) over-fetched ~2x, while the full-width hero under-fetched a 16:9 backdrop as a
 * square and cropped it. The target is the size the slot displays at, at the densest phone the
 * app runs on; the height follows the slot's aspect (2:3 posters, 16:9 backdrops/stills), so the
 * decoder never spends pixels the crop throws away. Heights are stored beside widths (not as a
 * float aspect) so a quality-capped width still derives the right height by integer ratio.
 *
 * [cappedByQuality] is the one place the Settings "Image quality" row still governs: poster-class
 * art never requests wider than the stored cap (HIGH/AUTO 640, MEDIUM 400, LOW 240) — the cap is
 * the promise the row makes, and a surface target above it only means "do not ask for more than
 * the slot needs". [Hero] and [DetailPoster] are the exceptions: they are the screen's focal art,
 * and their targets (1080 px, 720 px) sit above the 640 px ceiling — capping them would leave the
 * hero blurry and the detail poster exactly where it is today, which is the defect this change
 * exists to fix. Data Saver on a metered connection still shrinks every surface to the LOW width
 * (see [ImageSizingPolicy.decideForSurface]); that is the data-saving switch's job, not the
 * quality row's.
 */
enum class ImageSurface(
    val targetWidthPx: Int,
    val targetHeightPx: Int,
    val cappedByQuality: Boolean,
) {
    /** Poster tiles: home rails, browse/search grids, search rows, Continue Watching. Rail cards run ~100-132 dp wide (≈350 px @xhdpi); 360 px covers the slot through xxhdpi. */
    Rail(360, 540, true),

    /** The detail header's poster column: the screen's focal poster, also the accent sampler. */
    DetailPoster(720, 1080, false),

    /** Full-width 16:9 backdrops: the home hero slides and the detail hero. Never square, never capped. */
    Hero(1080, 608, false),

    /** 16:9 episode stills, Live TV logo plates, player up-next thumbs. */
    Still(360, 203, true),

    /** Small 2:3 row thumbs (48–72 dp): downloads, history, detail related rows, cast circles. */
    Thumb(240, 360, true),
}

/**
 * The pure rules behind [ImageSizing] and the load gate. Deliberately free of Android and Coil
 * types so the width table and the metered-data gate are assertable in a plain JVM test — the way
 * [com.raddstream.app.data.cache.SchedulerPolicy] is — rather than behind a device.
 *
 * The enum-to-pixel mapping is NOT restated here: it delegates to [UserPreferences.posterMaxWidthPx],
 * the one table the Settings row already computes. That delegation is the entire reason this object
 * exists. Six AsyncImage call sites each picking a size is how a "Battery saver" install quietly
 * keeps pulling 640px; one shared function, which every request and every test both go through, is
 * how the number cannot drift from what the setting claims.
 */
object ImageSizingPolicy {

    /** The widest poster to request for a stored quality name plus the mobile-data permission. */
    fun widthPxFor(qualityName: String, mobileDataAllowed: Boolean): Int =
        UserPreferences(
            imageQuality = ImageQuality.valueOfOrDefault(qualityName),
            downloadOnMobileData = mobileDataAllowed,
        ).posterMaxWidthPx

    /**
     * May a poster load on the network we are actually on? Loading is skipped only when the
     * connection is metered AND the viewer never granted mobile-data loading. Every other case —
     * unmetered Wi-Fi, or an explicit opt-in — loads, so a default install is unchanged: images
     * are never blocked on Wi-Fi, and the switch is off until the person flips it.
     */
    fun shouldLoad(imagesAllowedOnMobileData: Boolean, metered: Boolean): Boolean =
        !metered || imagesAllowedOnMobileData

    /** The single decision a call site turns into a request. Width is carried through, not recomputed. */
    fun decide(
        widthPx: Int,
        imagesAllowedOnMobileData: Boolean,
        metered: Boolean,
        dataSaver: Boolean = false,
    ): ImageRequestDecision {
        // Data Saver mode (Dec 2026): on a metered connection with Data
        // Saver on, posters drop to the LOW width — the smallest the
        // Settings row promises — instead of the quality row's width.
        // The load gate is unchanged: Data Saver shrinks posters, it never
        // blocks them (that is the mobile-data switch's job).
        val effectiveWidth = if (dataSaver && metered) {
            widthPxFor(ImageQuality.LOW.name, imagesAllowedOnMobileData)
        } else {
            widthPx
        }
        return ImageRequestDecision(effectiveWidth, shouldLoad(imagesAllowedOnMobileData, metered))
    }

    /**
     * Speed audit S-7 (Dec 2026): the per-surface form of [decide]. The surface's target is the
     * size the slot displays at; a poster-class surface ([ImageSurface.cappedByQuality]) never
     * requests wider than the stored quality cap, so HIGH/MEDIUM/LOW still mean what the Settings
     * row promises — a rail asks for 360 px on HIGH, 240 px on LOW. The focal surfaces (hero
     * 1080 px, detail poster 720 px) are not capped — their targets sit above the 640 px ceiling
     * and capping them would leave them exactly where they are today. Data Saver on a metered
     * connection still shrinks every surface to the LOW width, focal art included. The height
     * follows the surface's aspect at the effective width, so a capped rail decodes 240x360,
     * not 240x540.
     */
    fun decideForSurface(
        surface: ImageSurface,
        qualityWidthPx: Int,
        imagesAllowedOnMobileData: Boolean,
        metered: Boolean,
        dataSaver: Boolean = false,
    ): ImageRequestDecision {
        val baseWidth = if (surface.cappedByQuality) {
            minOf(surface.targetWidthPx, qualityWidthPx)
        } else {
            surface.targetWidthPx
        }
        // Data Saver mode (Dec 2026): same rule as [decide] — on a metered
        // connection it drops every surface to the LOW width, never blocks.
        val effectiveWidth = if (dataSaver && metered) {
            minOf(baseWidth, widthPxFor(ImageQuality.LOW.name, imagesAllowedOnMobileData))
        } else {
            baseWidth
        }
        val effectiveHeight = (effectiveWidth * surface.targetHeightPx / surface.targetWidthPx)
            .coerceAtLeast(1)
        return ImageRequestDecision(
            effectiveWidth,
            shouldLoad(imagesAllowedOnMobileData, metered),
            effectiveHeight,
        )
    }
}
