package com.raddstream.app.ui.screens

import androidx.compose.animation.AnimatedVisibilityScope
import androidx.compose.animation.SharedTransitionScope
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.raddstream.app.network.models.Post
import com.raddstream.app.network.models.WireText
import com.raddstream.app.ui.components.CatalogImage
import com.raddstream.app.ui.components.ImageFallbackCard
import com.raddstream.app.ui.components.UserWords
import com.raddstream.app.ui.components.posterMetaLine
import com.raddstream.app.ui.layout.CardGeometry
import com.raddstream.app.ui.theme.RaddTokens
import com.raddstream.app.ui.theme.posterSharedElement

/** Test tag on a search-result rich row, so a test can count result rows. */
internal const val SearchResultRowTag = "search-result-row"

/**
 * Design direction REFINED (Nov 2026): the rich row's second line — the
 * "more info" under year · type · ★ rating. Genres first (at most two),
 * then the first language, so a viewer comparing results sees what kind of
 * title it is and what it speaks without opening it. Blank when the row
 * carries neither. Pure, so a test can pin it without a composition.
 */
/**
 * The rich row's meta line — the full one (year · ★ rating · type), not
 * the card line: the row has room, and the rating is the point. This is
 * the old `posterMetaLine(post, compact = false)` composition, kept here
 * because [posterMetaLine] is language-only now (home-card direction, Nov
 * 2026) and must not grow a second shape for one caller.
 */
internal fun searchResultMetaLine(post: Post): String {
    return listOfNotNull(
        post.yearLabel,
        UserWords.displayRating(post.imdbRating)?.let { "★ $it" },
        post.typeLabel,
    ).joinToString(" · ")
}

internal fun searchResultDetailLine(post: Post): String {
    val genres = post.genreList.take(2).joinToString(", ")
    val language = WireText.listOf(post.language).firstOrNull()
    return listOfNotNull(
        genres.takeIf { it.isNotBlank() },
        language?.takeIf { it.isNotBlank() },
    ).joinToString(" · ")
}

/**
 * Design direction REFINED (Nov 2026): a search result is a rich row, not
 * a poster card. Search must look DIFFERENT from Home — YouTube-style: a
 * bigger thumb on the left, the title, the rating and more info on the
 * right (year · type · ★ rating, then genres · language). Search shows
 * MORE than Home, because the viewer is comparing; Home cards stay poster
 * + title + language, and the rating lives here and on Detail.
 *
 * The thumb reuses the shared image loading ([CatalogImage] with its
 * prefetch/cache, retry and branded fallback) — only the row layout is
 * new. The thumb carries the shared element to the Detail hero, the same
 * "poster-<workId>" key the poster card used to carry.
 */
@Composable
internal fun SearchResultRow(
    post: Post,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    sharedTransitionScope: SharedTransitionScope? = null,
    animatedVisibilityScope: AnimatedVisibilityScope? = null,
) {
    val title = UserWords.detailTitle(
        displayTitle = post.displayTitleWire,
        cleanTitle = post.cleanTitle,
        title = post.title,
        year = post.year,
        contentType = post.contentType,
        languages = WireText.listOf(post.language),
    )
    val posterUrl = post.posterUrl?.takeIf { it.isNotBlank() }
    // The meta line is the full one — year · ★ rating · type — not the
    // compact card line: the row has room, and the rating is the point.
    val metaLine = searchResultMetaLine(post)
    val detailLine = searchResultDetailLine(post)
    Row(
        modifier = modifier
            .fillMaxWidth()
            .testTag(SearchResultRowTag)
            .clickable(onClick = onClick)
            .padding(vertical = 6.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Box(
            modifier = Modifier
                .width(CardGeometry.SEARCH_RESULT_ROW_THUMB_WIDTH_DP.dp)
                .aspectRatio(CardGeometry.POSTER_ASPECT)
                .clip(RaddTokens.Shape.Card)
                .posterSharedElement(
                    key = "poster-${post.workId ?: post.id}",
                    sharedTransitionScope = sharedTransitionScope,
                    animatedVisibilityScope = animatedVisibilityScope,
                ),
        ) {
            if (posterUrl == null) {
                // Video audit issue 32 (Nov 2026): no monogram here — the
                // same branded placeholder PosterCard paints (mark only,
                // never a two-letter box). The caption beside the thumb
                // already carries the title, and a monogram ("IO", "IC")
                // reads as content that is not there.
                ImageFallbackCard(
                    modifier = Modifier.fillMaxSize(),
                    label = null,
                )
            } else {
                CatalogImage(
                    url = posterUrl,
                    contentDescription = null,
                    modifier = Modifier.fillMaxSize(),
                    // A dead poster URL must not look like "no artwork
                    // exists" — the branded fallback says what failed.
                    // Video audit issue 32: no monogram on the error slot
                    // either — the branded placeholder, never a monogram.
                    // The caption beside the thumb already carries the
                    // title, so the fallback paints the mark only, never
                    // the title twice.
                    fallbackLabel = null,
                )
            }
        }
        Column(
            modifier = Modifier.weight(1f).padding(top = 2.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            var displayTitle by remember(title) {
                mutableStateOf(UserWords.breakableTitle(title))
            }
            Text(
                text = displayTitle,
                style = MaterialTheme.typography.titleSmall,
                fontWeight = FontWeight.SemiBold,
                color = MaterialTheme.colorScheme.onSurface,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
                onTextLayout = { layout ->
                    // Screenshot pass 3 (30 Nov 2026): the same
                    // visible-end trigger as PosterCard — the pass's
                    // search rows cut titles mid-word, and the ellipsized
                    // flag alone never fired for them. A last line whose
                    // visible end sits before the string's end is a cut.
                    val lastLine = layout.lineCount - 1
                    if (lastLine >= 0 &&
                        (
                            layout.isLineEllipsized(lastLine) ||
                                layout.getLineEnd(lastLine, visibleEnd = true) < displayTitle.length
                        )
                    ) {
                        val trimmed = UserWords.trimToWordBoundary(
                            displayTitle,
                            layout.getLineEnd(lastLine, visibleEnd = true),
                        )
                        if (trimmed != displayTitle) displayTitle = trimmed
                    }
                },
            )
            if (metaLine.isNotBlank()) {
                Text(
                    text = metaLine,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            if (detailLine.isNotBlank()) {
                var displayDetailLine by remember(detailLine) { mutableStateOf(detailLine) }
                Text(
                    text = displayDetailLine,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    onTextLayout = { layout ->
                        // Screenshot pass 3 (30 Nov 2026): the "genre
                        // chips" the pass saw cut off ("Th…") are this
                        // detail line (genres + language, one line, an
                        // ellipsis) — not chips. Same visible-end trim
                        // as the title: a cut backs off to the previous
                        // word boundary, so a genre never reads cut
                        // mid-word.
                        if (layout.lineCount > 0 &&
                            (
                                layout.isLineEllipsized(0) ||
                                    layout.getLineEnd(0, visibleEnd = true) < displayDetailLine.length
                            )
                        ) {
                            val trimmed = UserWords.trimToWordBoundary(
                                displayDetailLine,
                                layout.getLineEnd(0, visibleEnd = true),
                            )
                            if (trimmed != displayDetailLine) displayDetailLine = trimmed
                        }
                    },
                )
            }
        }
    }
}
