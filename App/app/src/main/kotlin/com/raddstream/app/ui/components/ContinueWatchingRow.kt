package com.raddstream.app.ui.components

import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.snap
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.ProgressBarRangeInfo
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.progressBarRangeInfo
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.raddstream.app.R
import com.raddstream.app.ui.layout.CardGeometry
import com.raddstream.app.ui.theme.RaddMotion
import com.raddstream.app.ui.theme.RaddTokens
import com.raddstream.app.viewmodel.ResumeTile

/**
 * Mockup (Nov 2026): one Continue Watching row — full width, thumb, title,
 * remaining label, green progress bar, and the 48dp remove ×. Tapping the
 * row resumes the title; the × removes the scope (Undo on the snackbar,
 * same as before).
 *
 * Audit Q13 (Dec 2026): moved out of HomeScreen so the Dashboard renders
 * the same resume rows Home does — one row, one implementation. The remove
 * is optional: Home passes its handler; the Dashboard passes none, so no ×
 * renders there and removal stays on Home (the Dashboard owns no removal
 * flow — a button that did nothing would be a lie).
 */
@Composable
internal fun ContinueWatchingRow(
    tile: ResumeTile,
    onClick: () -> Unit,
    onRemove: (() -> Unit)? = null,
    modifier: Modifier = Modifier,
    // Home's rail sits in a lazy list with no outer padding, so the row
    // carries its own gutter; the Dashboard's column already pads 16dp,
    // so it passes 0.dp and the row lines up with the cards.
    horizontalPadding: Dp = RaddTokens.Space.Gutter,
) {
    Surface(
        onClick = onClick,
        modifier = modifier
            .fillMaxWidth()
            .padding(horizontal = horizontalPadding, vertical = RaddTokens.Space.Xs),
        shape = RaddTokens.Shape.Card,
        color = MaterialTheme.colorScheme.surfaceVariant,
    ) {
        Row(
            modifier = Modifier.padding(RaddTokens.Space.Md),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            val thumbModifier = Modifier
                .width(CardGeometry.CONTINUE_WATCHING_ROW_THUMB_WIDTH_DP.dp)
                .aspectRatio(CardGeometry.POSTER_ASPECT)
                .clip(RaddTokens.Shape.Input)
            if (tile.post.posterUrl != null) {
                CatalogImage(
                    url = tile.post.posterUrl,
                    contentDescription = null,
                    // A4-F1: the one call site missing a label — a failed
                    // or hung thumb painted a labelless tile while the
                    // no-URL branch below already named the title.
                    fallbackLabel = tile.post.displayTitle,
                    modifier = thumbModifier,
                )
            } else {
                ImageFallbackCard(
                    label = tile.post.displayTitle,
                    modifier = thumbModifier,
                )
            }
            Column(
                modifier = Modifier
                    .weight(1f)
                    .padding(start = RaddTokens.Space.Md),
                verticalArrangement = Arrangement.spacedBy(RaddTokens.Space.Xs),
            ) {
                Text(
                    text = tile.post.displayTitle,
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.Bold,
                    color = MaterialTheme.colorScheme.onSurface,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
                // E2 Ratings (Nov 2026): the rail used to show where viewing
                // stopped and nothing about the title itself. The rating
                // rides one small line under the title — "★ 8.6" — and
                // only when the row actually carries one (rows written
                // before DB v12, and titles the catalog never rated, paint
                // nothing rather than a 0.0).
                UserWords.displayRating(tile.post.imdbRating)?.let { rating ->
                    Text(
                        text = "★ $rating",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                tile.resumeLabel?.let { label ->
                    Text(
                        text = label,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                tile.progressFraction?.let { fraction ->
                    // Round 6 (motion): the bar glides to its value on a
                    // spring — animateFloatAsState starts at the target on
                    // first composition, so a golden still shows the
                    // settled fraction. The semantics keep the true value.
                    val animatedFraction by animateFloatAsState(
                        targetValue = fraction.coerceIn(0f, 1f),
                        animationSpec = if (rememberReduceMotion()) snap() else RaddMotion.defaultSpatial(),
                        label = "continueWatchingProgress",
                    )
                    LinearProgressIndicator(
                        progress = { animatedFraction },
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(4.dp) // token-exempt: progress-bar thickness, not spacing
                            .clip(RoundedCornerShape(50))
                            .semantics {
                                progressBarRangeInfo = ProgressBarRangeInfo(
                                    fraction,
                                    0f..1f,
                                )
                                contentDescription = tile.resumeLabel
                                    ?: "Continue watching progress"
                            },
                        color = MaterialTheme.colorScheme.primary,
                        trackColor = MaterialTheme.colorScheme.surface,
                    )
                }
            }
            // Audit #12: the remove is an explicit 48dp button in the
            // row's top-end corner — the same size and corner as the
            // broadcast dismiss and the trial-note dismiss — not
            // vertically centred, where it read as a third, different
            // placement.
            if (onRemove != null) {
                IconButton(
                    onClick = onRemove,
                    modifier = Modifier.size(48.dp).align(Alignment.Top),
                ) {
                    Icon(
                        painter = painterResource(R.drawable.ic_action_close),
                        contentDescription = "Remove ${tile.post.displayTitle} from Continue Watching",
                    )
                }
            }
        }
    }
}
