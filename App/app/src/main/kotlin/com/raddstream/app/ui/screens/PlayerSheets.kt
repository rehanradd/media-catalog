package com.raddstream.app.ui.screens

import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Slider
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.raddstream.app.R
import com.raddstream.app.player.AudioTrackMatcher
import com.raddstream.app.player.AudioTrackPolicy
import com.raddstream.app.player.DecoderMode
import com.raddstream.app.player.chapterTicks
import com.raddstream.app.player.GestureMapper
import com.raddstream.app.player.PlayerUiState
import com.raddstream.app.player.audio.EQ_GAIN_MAX_DB
import com.raddstream.app.player.audio.EQ_GAIN_MIN_DB
import com.raddstream.app.player.audio.EqPresets
import com.raddstream.app.player.QualityOption
import com.raddstream.app.player.SleepMode
import com.raddstream.app.player.SleepTimerState
import com.raddstream.app.player.StartDeadline
import com.raddstream.app.player.SubtitleColor
import com.raddstream.app.player.SubtitleEdge
import com.raddstream.app.player.SubtitleFont
import com.raddstream.app.player.subtitles.SubtitleOffset
import com.raddstream.app.player.playingVideoVariantLabel
import com.raddstream.app.player.qualityCostPerHour
import com.raddstream.app.ui.theme.RaddCurrent500
import com.raddstream.app.ui.theme.RaddTokens
import com.raddstream.app.ui.theme.brandSp
import com.raddstream.app.viewmodel.PlayerViewModel
import com.raddstream.app.viewmodel.formatTime
import kotlinx.coroutines.launch
import kotlin.math.roundToInt


// ── Sheets ─────────────────────────────────────────────────────────────────────

/**
 * The playback-speed sheet (Stitch popups mockup): a bottom sheet with
 * a drag handle (ModalBottomSheet's own, via PlayerSheet), a title with
 * an X, and the six speeds as vertical rows — the current one jade with
 * a check. The old horizontal chip strip is gone. The speed itself is
 * untouched: it still resets to 1.0 per title, and the 2× boost note
 * stays below the rows.
 */
@Composable
internal fun SpeedSheet(state: PlayerUiState, vm: PlayerViewModel) {
    PlayerSheet(onDismiss = { vm.hideSpeedSheet() }) {
        Column(
            Modifier
                .verticalScroll(rememberScrollState())
                .padding(bottom = 12.dp),
        ) {
            SheetTitle(stringResource(R.string.player_speed_title), onDismiss = { vm.hideSpeedSheet() })
            // Spacious pass: the six speeds as a 3×2 grid of 48dp cells —
            // the same jade-fill + check language as QualityRow — instead
            // of six stacked 56dp rows. A pick still closes the sheet.
            GestureMapper.SHEET_PRESETS.chunked(3).forEach { row ->
                SheetSegmentedRow(
                    cells = row.map { preset ->
                        SheetSegmentedCell(
                            label = stringResource(R.string.player_speed_short, preset),
                            selected = state.speed == preset,
                        ) { vm.setSpeed(preset); vm.hideSpeedSheet() }
                    },
                )
            }
            Spacer(Modifier.height(12.dp))
            Text(
                stringResource(R.string.player_boost_note),
                color = Color.White.copy(alpha = 0.55f),
                fontSize = brandSp(12),
                modifier = Modifier.padding(horizontal = 16.dp),
            )
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun QualitySheet(state: PlayerUiState, vm: PlayerViewModel) {
    PlayerSheet(onDismiss = { vm.hideQualitySheet() }) {
        Column(
            Modifier
                .verticalScroll(rememberScrollState())
                .padding(bottom = 12.dp),
        ) {
            SheetTitle(stringResource(R.string.player_quality_title), onDismiss = { vm.hideQualitySheet() })
            // A1: the live variant — what is actually playing inside the
            // master's variants — rides on the row that owns the choice:
            // the Auto row while Auto is on, the picked rung's row while
            // manual. The "Playing" marker names the rung; this names the
            // variant, so a 1080p rung playing its 480p variant says so.
            val playingVariant = playingVideoVariantLabel(state.playingVideoHeight, state.playingVideoBitrate)
            QualityRow(
                title = stringResource(R.string.player_quality_auto),
                detail = listOfNotNull(
                    if (state.qualityAuto) stringResource(R.string.player_quality_auto_detail) else null,
                    if (state.qualityAuto) playingVariant else null,
                ).joinToString(" · ").takeIf { it.isNotEmpty() },
                selected = state.qualityAuto,
                onClick = { vm.selectQualityBand("auto") },
            )
            // 26: Data Saver sits next to Auto — the viewer who is on mobile data
            // caps Auto at 480p from the same sheet that picks the quality.
            Row(
                Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp, vertical = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f)) {
                    Text(
                        stringResource(R.string.player_data_saver),
                        color = Color.White,
                        fontSize = brandSp(14),
                    )
                    Text(
                        stringResource(R.string.player_data_saver_detail),
                        color = Color.White.copy(alpha = 0.5f),
                        fontSize = brandSp(12),
                    )
                }
                Switch(
                    checked = state.dataSaver,
                    onCheckedChange = { vm.toggleDataSaver() },
                    // P2-elementhunt: the M3 Expressive thumb — a check in the
                    // thumb when on, matching the other switches in this file.
                    thumbContent = if (state.dataSaver) {
                        { Icon(painter = painterResource(R.drawable.ic_action_check), contentDescription = null, modifier = Modifier.size(SwitchDefaults.IconSize)) }
                    } else null,
                )
            }
            // Frame-audit P2 (29 Nov 2026): when Data Saver capped Auto's
            // start, the sheet says so in plain words — the viewer knows
            // why playback began at 480p, and that tapping a rung above
            // plays higher. Never shown for an explicit start: that was
            // never capped.
            if (state.dataSaverCappedStart) {
                Text(
                    stringResource(R.string.player_data_saver_capped_start),
                    color = MaterialTheme.colorScheme.primary,
                    fontSize = brandSp(12),
                    modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp),
                )
            }
            state.qualityRungs.forEach { rung ->
                val selected = !state.qualityAuto && rung.band == state.qualityBand
                QualityRow(
                    title = rung.label?.takeIf { it.isNotBlank() } ?: rung.band.uppercase(),
                    // The cost shows before the tap (plan §5 step 9) — the "Playing"
                    // word only joins it when this rung is the one playing now.
                    // 2-button detail (Nov 2026): the size when the server
                    // named one (never invented), and the format in plain
                    // words — "plays in this app" for a playlist stream,
                    // "plays in any app" for a direct file. A rung whose
                    // copy was never probed claims neither.
                    detail = listOfNotNull(
                        qualityCostPerHour(rung.band),
                        rung.sizeBytes?.takeIf { it > 0 }?.let { QualityOption.formatBytes(it) },
                        when (rung.isHls) {
                            true -> stringResource(R.string.player_plays_in_this_app)
                            false -> stringResource(R.string.player_plays_in_any_app)
                            null -> null
                        },
                        if (selected) stringResource(R.string.player_playing) else null,
                        // A1: the variant actually playing, next to the
                        // "Playing" marker — rung and variant named apart.
                        if (selected) playingVariant else null,
                    ).joinToString(" · ").takeIf { it.isNotEmpty() },
                    selected = selected,
                    onClick = { vm.selectQualityBand(rung.band) },
                )
            }
            Text(
                stringResource(R.string.player_quality_note),
                color = Color.White.copy(alpha = 0.55f),
                fontSize = brandSp(12),
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
            )
        }
    }
}

@Composable
private fun QualityRow(title: String, detail: String?, selected: Boolean, onClick: () -> Unit) {
    Row(
        Modifier
            .fillMaxWidth()
            .clickableNoRipple(onClick)
            .heightIn(min = MinControlTarget)
            // D-43: a selected rung is filled, not just green text.
            .background(
                if (selected) RaddCurrent500.copy(alpha = 0.15f) else Color.Transparent,
                MaterialTheme.shapes.small,
            )
            .padding(horizontal = 16.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        // Spacious pass: the detail (cost · size · format · Playing) moves
        // to its own 11sp second line under the title, so the row never
        // wraps — 48dp with a title alone, ~51dp with the detail line.
        Column(Modifier.weight(1f)) {
            Text(
                title,
                color = if (selected) RaddCurrent500 else Color.White,
                fontSize = brandSp(14),
                fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            if (detail != null) {
                Text(
                    detail,
                    color = Color.White.copy(alpha = 0.5f),
                    fontSize = brandSp(11),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
        if (selected) {
            Spacer(Modifier.width(8.dp))
            Icon(painter = painterResource(R.drawable.ic_action_check), contentDescription = null, tint = RaddCurrent500, modifier = Modifier.size(18.dp))
        }
    }
}

/**
 * One source in the Switch source sheet (Stitch popups mockup): the
 * quality label, the file's real size when the bundle knows it, a small
 * grey "Playing" pill on the print that is playing now, and the jade
 * check — the same selected-row language as [QualityRow], with the pill
 * the mockup draws instead of a plain "Playing" suffix. No size is ever
 * invented: sizeBytes 0 means the bundle never measured it, so the row
 * shows the label alone. Internal, like the other mockup surfaces, so
 * the row can be composed in a test.
 */
@Composable
internal fun SwitchSourceRow(title: String, sizeText: String?, playing: Boolean, onClick: () -> Unit) {
    Row(
        Modifier
            .fillMaxWidth()
            .clickableNoRipple(onClick)
            .heightIn(min = MinControlTarget)
            .background(
                if (playing) RaddCurrent500.copy(alpha = 0.15f) else Color.Transparent,
                MaterialTheme.shapes.small,
            )
            .padding(horizontal = 16.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            title,
            color = if (playing) RaddCurrent500 else Color.White,
            fontSize = brandSp(14),
            fontWeight = if (playing) FontWeight.SemiBold else FontWeight.Normal,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f, fill = false),
        )
        if (sizeText != null) {
            Spacer(Modifier.width(8.dp))
            Text(sizeText, color = Color.White.copy(alpha = 0.5f), fontSize = brandSp(12))
        }
        if (playing) {
            Spacer(Modifier.width(8.dp))
            Surface(
                color = Color.White.copy(alpha = 0.12f),
                shape = RoundedCornerShape(10.dp),
            ) {
                Text(
                    stringResource(R.string.player_playing),
                    color = Color.White.copy(alpha = 0.7f),
                    fontSize = brandSp(11),
                    modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp),
                )
            }
        }
        Spacer(Modifier.weight(1f))
        if (playing) Icon(painter = painterResource(R.drawable.ic_action_check), contentDescription = null, tint = RaddCurrent500, modifier = Modifier.size(18.dp))
    }
}

/**
 * The sleep-timer sheet (Stitch popups mockup): a bottom sheet with a
 * drag handle, a title with an X, and the rows in the mockup's order —
 * Off first (checked while the timer is off), then 15/30/45/60 minutes,
 * then End of episode. A running countdown marks its own preset: the
 * smallest offered preset the remaining time still fits in, so the check
 * follows the timer instead of freezing at the pick. The fading line and
 * the fade note stay; the behaviour is untouched.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun SleepSheet(state: PlayerUiState, vm: PlayerViewModel) {
    PlayerSheet(onDismiss = { vm.hideSleepSheet() }) {
        Column(
            Modifier
                .verticalScroll(rememberScrollState())
                .padding(bottom = 12.dp),
        ) {
            SheetTitle(stringResource(R.string.player_sleep_timer), onDismiss = { vm.hideSleepSheet() })
            if (state.sleep.mode == SleepMode.COUNTDOWN) {
                Text(
                    stringResource(R.string.player_sleep_fading, state.sleep.remainingMs.formatTime()),
                    color = RaddCurrent500,
                    fontSize = brandSp(14),
                    modifier = Modifier.padding(horizontal = 16.dp, vertical = 6.dp),
                )
            }
            // The preset the countdown is running from: remaining time only
            // ever falls, so it is the smallest offered preset it still
            // fits in. Zero remaining means the timer fired — no preset.
            val runningPreset = if (state.sleep.mode == SleepMode.COUNTDOWN && state.sleep.remainingMs > 0) {
                SleepTimerState.SHEET_PRESETS_MS.filter { it >= state.sleep.remainingMs }.minOrNull()
            } else {
                null
            }
            SheetRow(
                label = stringResource(R.string.player_off_label),
                selected = state.sleep.mode == SleepMode.OFF,
                // PL-2: a pick closes the sheet, like Quality/More.
            ) { vm.cancelSleep(); vm.hideSleepSheet() }
            // Spacious pass: the four presets as ONE 48dp segmented row
            // (15/30/45/60) instead of four stacked rows — the check
            // follows the running countdown, as before.
            SheetSegmentedRow(
                cells = SleepTimerState.SHEET_PRESETS_MS.map { preset ->
                    SheetSegmentedCell(
                        label = stringResource(R.string.player_sleep_preset_minutes, preset / 60_000),
                        selected = preset == runningPreset,
                    ) { vm.startSleepCountdown(preset); vm.hideSleepSheet() }
                },
            )
            SheetRow(
                label = stringResource(R.string.player_sleep_at_end),
                selected = state.sleep.mode == SleepMode.END_OF_VIDEO,
            ) { vm.sleepAtVideoEnd(); vm.hideSleepSheet() }
            Text(
                stringResource(R.string.player_sleep_note, state.sleep.fadeMs / 1000),
                color = Color.White.copy(alpha = 0.55f),
                fontSize = brandSp(12),
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 6.dp),
            )
        }
    }
}

/**
 * Spacious pass — the button equivalent of a slider, merged with its
 * label into ONE 48dp row: the label left, the value centre, a − button
 * and a + button (48dp each) right. The slider sits directly below with
 * no gap, so label + stepper + slider read as one control. A tap moves
 * exactly one step, for the viewer who cannot or will not drag. The
 * value label is the slider's own label, so the two never disagree.
 */
@Composable
private fun StepperHeaderRow(
    label: String,
    valueLabel: String,
    onDown: () -> Unit,
    onUp: () -> Unit,
    downDescription: String,
    upDescription: String,
) {
    Row(
        Modifier
            .fillMaxWidth()
            .heightIn(min = MinControlTarget)
            .padding(horizontal = 16.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            label,
            color = Color.White,
            fontSize = brandSp(14),
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f),
        )
        Text(
            valueLabel,
            color = Color.White,
            fontSize = brandSp(14),
            textAlign = TextAlign.Center,
        )
        Spacer(Modifier.width(8.dp))
        IconButton(onClick = onDown, modifier = Modifier.size(MinControlTarget)) {
            Icon(painter = painterResource(R.drawable.ic_action_remove), contentDescription = downDescription, tint = Color.White)
        }
        IconButton(onClick = onUp, modifier = Modifier.size(MinControlTarget)) {
            Icon(painter = painterResource(R.drawable.ic_action_add), contentDescription = upDescription, tint = Color.White)
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun SubtitleSettingsSheet(state: PlayerUiState, vm: PlayerViewModel) {
    val ctx = LocalContext.current
    val externalSubtitleFallback = stringResource(R.string.player_external_subtitle)
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri: Uri? ->
        if (uri != null) {
            val name = queryDisplayName(ctx, uri) ?: externalSubtitleFallback
            val hint = name.substringAfterLast('.', "srt").lowercase()
            vm.addExternalSubtitle(url = uri.toString(), label = name, formatHint = hint)
        }
    }
    PlayerSheet(onDismiss = { vm.hideSubtitleSheet() }) {
        Column(
            Modifier
                .verticalScroll(rememberScrollState())
                .padding(bottom = 12.dp),
        ) {
            SheetTitle(stringResource(R.string.player_audio_subtitles_title), onDismiss = { vm.hideSubtitleSheet() })
            // Hate-audit H25: the audio-language switch lives here now, one
            // tap from the Subtitles primary — the Plex pattern was audio
            // buried two taps deep in More. The full audio controls (stereo,
            // audio-only, boost) stay in the Tracks sheet behind More; this
            // section is the language switch only.
            if (state.audioTracks.isNotEmpty()) {
                SheetSection(stringResource(R.string.player_audio_title))
                state.audioTracks.forEach { track ->
                    SheetRow(
                        // PL-15: one clean name — the language's real name
                        // ("Hindi", "English"), never the muxer's site tag
                        // ("MoviezGuru.vip · hi") — and one source for the
                        // checkmark, so the VM intent and Media3's report
                        // can no longer check two rows at once.
                        label = AudioTrackMatcher.displayAudioName(track.language, track.label)
                            ?: track.label,
                        selected = track.id == state.selectedAudioId,
                        // PL-2: a pick closes the sheet. PL-4: it announces
                        // itself too — the merged pick both says its name
                        // and closes the sheet.
                    ) { vm.selectAudioTrack(track, announce = true); vm.hideSubtitleSheet() }
                }
                // Spacious pass: the "Preferred audio" note lives in the
                // Tracks sheet only — it was duplicated here, one line
                // under the same rows.
                Spacer(Modifier.height(8.dp))
            }
            // App-design audit #6: a subtitle sheet with no tracks is one
            // clear action, not an empty panel with a size slider for a
            // track that does not exist. The size/position/style controls
            // below only appear once a track is loaded.
            val hasTrack = state.subtitleTracks.isNotEmpty() ||
                state.bundleSubtitleTracks.isNotEmpty() ||
                state.customSubtitleLoaded != null || state.nativeExternals.isNotEmpty()
            if (!hasTrack) {
                Text(
                    stringResource(R.string.player_subtitle_none),
                    color = Color.White.copy(alpha = 0.6f),
                    fontSize = brandSp(12),
                    modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp),
                )
                Spacer(Modifier.height(12.dp))
                Button(
                    shape = RaddTokens.Shape.Pill,
                    onClick = { picker.launch(arrayOf("*/*")) },
                    modifier = Modifier.padding(horizontal = 16.dp).fillMaxWidth().heightIn(min = 48.dp),
                ) {
                    Text(stringResource(R.string.player_subtitle_browse))
                }
                Spacer(Modifier.height(8.dp))
                return@Column
            }
            SheetSection(stringResource(R.string.player_sheet_section_tracks))
            state.subtitleTracks.forEach { track ->
                // PL-15: same clean name as the audio rows — a subtitle
                // track stamped "MoviezGuru.vip" reads "English" when it
                // declares one, "Subtitle N" when it declares none.
                // PL-2 + PL-4: a pick both announces itself and closes
                // the sheet.
                SheetRow(
                    label = AudioTrackMatcher.displayAudioName(track.language, track.label)
                        ?: track.label,
                    selected = track.id == state.selectedSubtitleId,
                ) {
                    vm.selectSubtitleTrack(track, announce = true); vm.hideSubtitleSheet()
                }
            }
            // G7: the bundle's overlay languages (SRT/VTT/ASS) — Media3
            // cannot list them, because they ride our overlay instead of
            // the MediaItem. A pick swaps the overlay file; playback never
            // restarts and the position never moves.
            state.bundleSubtitleTracks.forEach { track ->
                SheetRow(
                    label = AudioTrackMatcher.displayAudioName(track.language, track.label)
                        ?: track.label,
                    selected = track.id == state.selectedSubtitleId,
                ) {
                    vm.selectBundleSubtitle(track, announce = true); vm.hideSubtitleSheet()
                }
            }
            if (state.selectedSubtitleId != null) {
                SheetRow(label = stringResource(R.string.player_subtitle_turn_off)) {
                    vm.selectSubtitleTrack(null, announce = true); vm.hideSubtitleSheet()
                }
            }

            Spacer(Modifier.height(8.dp))
            SheetSection(stringResource(R.string.player_sheet_section_appearance))
            // Spacious pass: label + stepper in one 48dp row, slider
            // directly below with no gap — one control, not three.
            StepperHeaderRow(
                label = stringResource(R.string.player_subtitle_size_label),
                valueLabel = stringResource(R.string.player_percent, state.subtitle.sizePercent),
                onDown = { vm.setSubtitleSettings(state.subtitle.copy(sizePercent = (state.subtitle.sizePercent - 10).coerceIn(50, 200))) },
                onUp = { vm.setSubtitleSettings(state.subtitle.copy(sizePercent = (state.subtitle.sizePercent + 10).coerceIn(50, 200))) },
                downDescription = stringResource(R.string.player_subtitle_size_down),
                upDescription = stringResource(R.string.player_subtitle_size_up),
            )
            Slider(
                value = state.subtitle.sizePercent.toFloat(),
                onValueChange = { vm.setSubtitleSettings(state.subtitle.copy(sizePercent = it.toInt())) },
                valueRange = 50f..200f,
                modifier = Modifier.padding(horizontal = 16.dp),
            )

            StepperHeaderRow(
                label = stringResource(R.string.player_subtitle_position_label),
                valueLabel = stringResource(R.string.player_percent, (state.subtitle.bottomFraction * 100).toInt()),
                onDown = { vm.setSubtitleSettings(state.subtitle.copy(bottomFraction = (state.subtitle.bottomFraction - 0.05f).coerceIn(0f, 0.3f))) },
                onUp = { vm.setSubtitleSettings(state.subtitle.copy(bottomFraction = (state.subtitle.bottomFraction + 0.05f).coerceIn(0f, 0.3f))) },
                downDescription = stringResource(R.string.player_subtitle_position_down),
                upDescription = stringResource(R.string.player_subtitle_position_up),
            )
            Slider(
                value = state.subtitle.bottomFraction,
                onValueChange = { vm.setSubtitleSettings(state.subtitle.copy(bottomFraction = it)) },
                valueRange = 0f..0.3f,
                modifier = Modifier.padding(horizontal = 16.dp),
            )

            // One control owns the offset: this row hands over to the sheet with the live
            // slider and the ±0.05s/±0.5s buttons, so the two can never disagree.
            SheetRow(label = stringResource(R.string.player_subtitle_sync, SubtitleOffset.format(state.subtitle.delayMs))) {
                vm.showSubtitleOffsetSheet()
            }

            val switchHaptics = LocalHapticFeedback.current
            Row(Modifier.padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(stringResource(R.string.player_subtitle_bold), color = Color.White, fontSize = brandSp(14), modifier = Modifier.weight(1f))
                Switch(
                    checked = state.subtitle.bold,
                    onCheckedChange = {
                        switchHaptics.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                        vm.setSubtitleSettings(state.subtitle.copy(bold = it))
                    },
                    thumbContent = if (state.subtitle.bold) {
                        { Icon(painter = painterResource(R.drawable.ic_action_check), contentDescription = null, modifier = Modifier.size(SwitchDefaults.IconSize)) }
                    } else null,
                )
            }
            Row(Modifier.padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(stringResource(R.string.player_subtitle_background), color = Color.White, fontSize = brandSp(14), modifier = Modifier.weight(1f))
                Switch(
                    checked = state.subtitle.textBackground,
                    onCheckedChange = {
                        switchHaptics.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                        vm.setSubtitleSettings(state.subtitle.copy(textBackground = it))
                    },
                    thumbContent = if (state.subtitle.textBackground) {
                        { Icon(painter = painterResource(R.drawable.ic_action_check), contentDescription = null, modifier = Modifier.size(SwitchDefaults.IconSize)) }
                    } else null,
                )
            }

            Text(
                stringResource(R.string.player_subtitle_colour),
                color = Color.White,
                fontSize = brandSp(14),
                modifier = Modifier.padding(horizontal = 16.dp),
            )
            Row(
                Modifier.padding(horizontal = 16.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                SubtitleColor.entries.forEach { colour ->
                    SubtitleColourSwatch(
                        colour = colour,
                        selected = colour == state.subtitle.colour,
                        onSelect = { vm.setSubtitleSettings(state.subtitle.copy(colour = colour)) },
                    )
                }
            }

            Text(
                stringResource(R.string.player_subtitle_font),
                color = Color.White,
                fontSize = brandSp(14),
                modifier = Modifier.padding(horizontal = 16.dp),
            )
            // Spacious pass: the three fonts as ONE 48dp segmented row.
            SheetSegmentedRow(
                cells = SubtitleFont.entries.map { font ->
                    SheetSegmentedCell(
                        label = font.label,
                        selected = font == state.subtitle.font,
                    ) { vm.setSubtitleSettings(state.subtitle.copy(font = font)) }
                },
            )

            Text(
                stringResource(R.string.player_subtitle_edge),
                color = Color.White,
                fontSize = brandSp(14),
                modifier = Modifier.padding(horizontal = 16.dp),
            )
            // Spacious pass: the three edges as ONE 48dp segmented row.
            SheetSegmentedRow(
                cells = SubtitleEdge.entries.map { edge ->
                    SheetSegmentedCell(
                        label = edge.label,
                        selected = edge == state.subtitle.edge,
                    ) { vm.setSubtitleSettings(state.subtitle.copy(edge = edge)) }
                },
            )

            Row(Modifier.padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(stringResource(R.string.player_subtitle_embedded_styles), color = Color.White, fontSize = brandSp(14), modifier = Modifier.weight(1f))
                Switch(
                    checked = state.subtitle.useEmbeddedStyles,
                    onCheckedChange = {
                        switchHaptics.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                        vm.setSubtitleSettings(state.subtitle.copy(useEmbeddedStyles = it))
                    },
                    thumbContent = if (state.subtitle.useEmbeddedStyles) {
                        { Icon(painter = painterResource(R.drawable.ic_action_check), contentDescription = null, modifier = Modifier.size(SwitchDefaults.IconSize)) }
                    } else null,
                )
            }
            Text(
                stringResource(R.string.player_subtitle_embedded_styles_note),
                color = Color.White.copy(alpha = 0.55f),
                fontSize = brandSp(11),
                modifier = Modifier.padding(horizontal = 16.dp),
            )
            Text(
                stringResource(R.string.player_subtitle_gesture_hint),
                color = Color.White.copy(alpha = 0.55f),
                fontSize = brandSp(11),
                modifier = Modifier.padding(horizontal = 16.dp),
            )

            Spacer(Modifier.height(8.dp))
            SheetRow(label = stringResource(R.string.player_subtitle_load)) {
                picker.launch(arrayOf("*/*"))
            }
            if (state.customSubtitleLoaded != null) {
                SheetRow(label = stringResource(R.string.player_subtitle_remove, state.customSubtitleLoaded ?: "")) { vm.removeCustomSubtitle() }
                Text(
                    stringResource(R.string.player_subtitle_sync_note),
                    color = Color.White.copy(alpha = 0.55f),
                    fontSize = brandSp(11),
                    modifier = Modifier.padding(horizontal = 16.dp),
                )
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun TracksSheet(state: PlayerUiState, vm: PlayerViewModel) {
    PlayerSheet(onDismiss = { vm.hideTracksSheet() }) {
        Column(
            Modifier
                .verticalScroll(rememberScrollState())
                .padding(bottom = 12.dp),
        ) {
            SheetTitle(stringResource(R.string.player_audio_tracks), onDismiss = { vm.hideTracksSheet() })
            if (state.audioTracks.isEmpty()) {
                Text(
                    stringResource(R.string.player_track_none),
                    color = Color.White.copy(alpha = 0.6f),
                    fontSize = brandSp(12),
                    modifier = Modifier.padding(horizontal = 16.dp),
                )
            }
            state.audioTracks.forEach { track ->
                SheetRow(
                    // PL-15: see the Subtitles sheet — one clean name, one
                    // checkmark source. PL-2: a pick closes the sheet.
                    label = AudioTrackMatcher.displayAudioName(track.language, track.label)
                        ?: track.label,
                    selected = track.id == state.selectedAudioId,
                ) { vm.selectAudioTrack(track, announce = true); vm.hideTracksSheet() }
            }
            if (state.audioTracks.isNotEmpty()) {
                SheetRow(label = stringResource(R.string.player_cycle_audio), enabled = state.canCycleAudio) {
                    vm.cycleAudioTrack(); vm.hideTracksSheet()
                }
                // The preferred-audio note names the preference only when it
                // names a real language: a stored preference of "und" or
                // "Unknown" is a missing value, not a language, so the line
                // is hidden instead of reading "Preferred audio: und".
                val preferredAudioName = state.preferredAudioLanguage?.let {
                    AudioTrackPolicy.nameFor(it) ?: AudioTrackMatcher.displayableLanguageTag(it)
                }
                if (preferredAudioName != null) {
                    Text(
                        stringResource(
                            R.string.player_preferred_audio,
                            preferredAudioName,
                        ),
                        color = Color.White.copy(alpha = 0.55f),
                        fontSize = brandSp(11),
                        modifier = Modifier.padding(horizontal = 16.dp),
                    )
                }
            }
            Spacer(Modifier.height(10.dp))
            // Spacious pass: Stereo + Audio-only as ONE 48dp row with two
            // toggle cells (label + Switch each) instead of two stacked
            // rows — both stay one tap away, side by side.
            SheetTogglePair(
                leftLabel = stringResource(R.string.player_stereo_only_toggle),
                leftChecked = state.stereoOnly,
                onLeftChange = { vm.toggleStereoOnly() },
                rightLabel = stringResource(R.string.player_audio_only_toggle),
                rightChecked = state.audioOnly,
                onRightChange = { vm.toggleAudioOnly() },
            )
            Text(
                stringResource(R.string.player_stereo_note),
                color = Color.White.copy(alpha = 0.55f),
                fontSize = brandSp(11),
                modifier = Modifier.padding(horizontal = 16.dp),
            )
        }
    }
}

/**
 * MX #6 (chrome diet): a moment is shareable only when the playing rendition
 * carries a stream handle to link to. A local file has none (streamId is
 * blank or "local") — the same guard `PlayerViewModel.shareMoment()` applies
 * before emitting. Pure, so the sheet and the tests read the same rule.
 */
internal fun canShareMoment(state: PlayerUiState): Boolean {
    val streamId = state.activeRendition?.playback?.streamId?.trim()
    return !streamId.isNullOrBlank() && streamId != "local"
}

/**
 * The More sheet (plan §4.3): every control that is not one of the six primaries,
 * grouped exactly like MX's overflow — Playback / Subtitle / Audio / Tools. Nothing
 * was deleted in step 3, only moved here from the bottom row; every row below calls
 * the same ViewModel function its button used to call. A row that opens another
 * sheet or dialog hides More first (the PrintLogSheet pattern), so two sheets never
 * stack; a row that acts directly closes More too, so the viewer sees the picture,
 * not the menu, after the tap. Lock is not here — it lives in the top bar already.
 * The 0–200% audio boost lives in Settings → Audio now (P1-15, audit B-18),
 * not in the player at all.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun MoreSheet(state: PlayerUiState, vm: PlayerViewModel, onEnterPip: () -> Unit) {
    PlayerSheet(onDismiss = { vm.hideMoreSheet() }) {
        Column(
            Modifier
                .verticalScroll(rememberScrollState())
                .padding(bottom = 12.dp),
        ) {
            SheetTitle(stringResource(R.string.player_more), onDismiss = { vm.hideMoreSheet() })
            SheetSection(stringResource(R.string.player_more_playback))
            SheetRow(label = stringResource(R.string.player_speed_label, state.speed)) {
                vm.hideMoreSheet()
                vm.showSpeedSheet()
            }
            // P1-15 (audit B-17): the fixed bottom row carries no Quality
            // pill anymore, so Quality lives here — the row names the rung
            // in play, and the sheet is the single owner of the switch.
            // The sheet itself explains a single-rung title (Auto + the
            // one rung + the note), so the old pill's "says why instead
            // of opening a one-row sheet" rule is not lost, only moved.
            SheetRow(label = stringResource(R.string.player_quality_label, state.qualityLabel)) {
                vm.hideMoreSheet()
                vm.showQualitySheet()
            }
            SheetRow(label = stringResource(R.string.player_sleep_timer)) {
                vm.hideMoreSheet()
                vm.showSleepSheet()
            }
            // Spacious pass: frame-step back/forward as ONE 48dp row —
            // two half-width cells — instead of two stacked rows.
            SheetTwoCells(
                leftLabel = stringResource(R.string.player_frame_back),
                onLeft = {
                    vm.hideMoreSheet()
                    vm.stepFrame(-1)
                },
                rightLabel = stringResource(R.string.player_frame_forward),
                onRight = {
                    vm.hideMoreSheet()
                    vm.stepFrame(1)
                },
            )
            // A-B repeat (§5 P14): set the two points of the loop. The sheet stays
            // open for both taps — setting A then B is one visit, not two — and the
            // row labels show the points once they are set, so the segment is visible.
            // Spacious pass: Set A / Set B / Clear as ONE 48dp row — A-time
            // and B-time as half-width cells, Clear as an icon-only X.
            Row(
                Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 4.dp)
                    .heightIn(min = MinControlTarget),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                SheetCell(
                    label = state.abRepeat.aMs?.let {
                        stringResource(R.string.player_ab_point, "A", it.formatTime())
                    } ?: stringResource(R.string.player_ab_set_a),
                    onClick = { vm.setAbPointA() },
                    modifier = Modifier.weight(1f),
                )
                SheetCell(
                    label = state.abRepeat.bMs?.let {
                        stringResource(R.string.player_ab_point, "B", it.formatTime())
                    } ?: stringResource(R.string.player_ab_set_b),
                    onClick = { vm.setAbPointB() },
                    modifier = Modifier.weight(1f),
                )
                val abClearEnabled = state.abRepeat.hasA || state.abRepeat.hasB
                IconButton(
                    onClick = { vm.clearAbRepeat() },
                    enabled = abClearEnabled,
                    modifier = Modifier.size(MinControlTarget),
                ) {
                    Icon(
                        painter = painterResource(R.drawable.ic_action_close),
                        contentDescription = stringResource(R.string.player_ab_clear),
                        tint = Color.White.copy(alpha = if (abClearEnabled) 0.7f else 0.35f),
                        modifier = Modifier.size(20.dp),
                    )
                }
            }
            // Spacious pass: ±10s as ONE 48dp row — two half-width cells.
            SheetTwoCells(
                leftLabel = stringResource(R.string.player_rewind_10),
                onLeft = {
                    vm.hideMoreSheet()
                    vm.seekBy(-10_000)
                },
                rightLabel = stringResource(R.string.player_forward_10),
                onRight = {
                    vm.hideMoreSheet()
                    vm.seekBy(10_000)
                },
            )
            SheetRow(label = stringResource(R.string.player_aspect_label, state.aspect.label)) {
                vm.hideMoreSheet()
                vm.cycleAspect()
            }
            SheetRow(label = stringResource(R.string.player_orientation_label, state.orientation.label)) {
                vm.hideMoreSheet()
                vm.toggleOrientation()
            }
            if (state.pureCinemaAllowed) {
                SheetRow(label = stringResource(R.string.player_cinema_mode)) {
                    vm.hideMoreSheet()
                    vm.toggleViewMode()
                }
            }
            SheetSection(stringResource(R.string.player_subtitles_title))
            SheetRow(
                label = stringResource(
                    R.string.player_subtitles_label,
                    subtitleStatusLabel(state, stringResource(R.string.player_off)),
                ),
            ) {
                vm.hideMoreSheet()
                vm.showSubtitleSheet()
            }
            SheetRow(
                label = stringResource(
                    R.string.player_subtitle_sync,
                    SubtitleOffset.format(state.subtitle.delayMs),
                ),
            ) {
                vm.hideMoreSheet()
                vm.showSubtitleOffsetSheet()
            }
            SheetSection(stringResource(R.string.player_audio_title))
            SheetRow(label = stringResource(R.string.player_audio_tracks)) {
                vm.hideMoreSheet()
                vm.showTracksSheet()
            }
            SheetRow(label = stringResource(R.string.player_cycle_audio), enabled = state.canCycleAudio) {
                vm.hideMoreSheet()
                vm.cycleAudioTrack()
            }
            SheetRow(label = stringResource(R.string.player_audio_only_toggle)) {
                vm.hideMoreSheet()
                vm.toggleAudioOnly()
            }
            SheetRow(label = stringResource(R.string.player_stereo_only_toggle)) {
                vm.hideMoreSheet()
                vm.toggleStereoOnly()
            }
            // MX idea #8: the equalizer lives here, in the Audio section —
            // one tap from the boost slider's sheet, never a permanent
            // TopBar button (the chrome diet). The row shows the current
            // preset so the viewer knows what is playing.
            SheetRow(
                label = stringResource(
                    R.string.player_equalizer_with_preset,
                    eqPresetLabel(state.eqState.presetId),
                ),
            ) {
                vm.hideMoreSheet()
                vm.showEqSheet()
            }
            SheetSection(stringResource(R.string.player_more_tools))
            // PL-11: "Next episode" and "Calibrate" are series rows — a movie or
            // a local file has no next episode to play and nothing to calibrate.
            if (state.isSeriesScope) {
                SheetRow(label = stringResource(R.string.player_next_episode)) {
                    vm.hideMoreSheet()
                    vm.requestNextEpisode()
                }
            }
            SheetRow(label = stringResource(R.string.player_play_from_row)) {
                vm.hideMoreSheet()
                vm.showPlayFromDialog()
            }
            if (state.isSeriesScope) {
                SheetRow(label = stringResource(R.string.player_calibrate_row)) {
                    vm.hideMoreSheet()
                    vm.openCalibration()
                }
            }
            SheetRow(label = stringResource(R.string.player_prints_title)) {
                vm.hideMoreSheet()
                vm.showPrintSheet()
            }
            // MX #6 (chrome diet, quick-win F3): the row is hidden for local
            // bundles — the VM's shareMoment() guard is the second door, and
            // this is the first door its doc already promised. A row that can
            // only no-op is chrome that lies.
            if (canShareMoment(state)) {
                SheetRow(label = stringResource(R.string.player_share_moment)) {
                    vm.hideMoreSheet()
                    vm.shareMoment()
                }
            }
            SheetRow(label = stringResource(R.string.player_retry_row)) {
                vm.hideMoreSheet()
                vm.retryCurrentCandidates()
            }
            SheetRow(label = stringResource(R.string.player_open_external_row)) {
                vm.hideMoreSheet()
                vm.openWithExternalPlayer()
            }
            // Removal candidate 14 (player polish): the keep status line
            // under the scrubber is gone — it duplicated the Downloads
            // tab — but the keep ACTION stays reachable in the player.
            // "Keep for offline" starts the same keep the time row's tap
            // used to start; its progress lives in Downloads, where it
            // always did.
            SheetRow(label = stringResource(R.string.player_keep_offline)) {
                vm.hideMoreSheet()
                vm.keepCurrent()
            }
            SheetRow(label = stringResource(R.string.player_pip)) {
                vm.hideMoreSheet()
                onEnterPip()
            }
            // P0-10 (road to 100/100, audit B-16): the decoder switch lives
            // here now — the top bar no longer carries HW/SW text. It shows
            // only after a playback error (giveUp / deadlineGiveUp /
            // connectionError): a decoder switch is a support tool, not
            // everyday chrome. The row names the switch target and the mode
            // the player is in now, so the viewer knows what a tap changes.
            if (state.giveUp != null || state.deadlineGiveUp || state.connectionError != null) {
                SheetSection(stringResource(R.string.player_playback_issue))
                SheetRow(
                    label = if (state.decoderMode == DecoderMode.HARDWARE) {
                        stringResource(R.string.player_decoder_switch_to_software) +
                            " · " + stringResource(R.string.player_decoder_hw)
                    } else {
                        stringResource(R.string.player_decoder_switch_to_hardware) +
                            " · " + stringResource(R.string.player_decoder_sw)
                    },
                ) {
                    vm.hideMoreSheet()
                    vm.toggleDecoderMode()
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class, ExperimentalFoundationApi::class)
@Composable
internal fun PrintLogSheet(state: PlayerUiState, vm: PlayerViewModel) {
    // PL-6: the ranks, the failover log and the failover policy are debug, not
    // viewer-facing — they sit behind a long-press on the "Prints" title. The
    // sheet itself shows only quality, format and which print is playing.
    var debugVisible by remember { mutableStateOf(false) }
    PlayerSheet(onDismiss = { vm.hidePrintSheet() }) {
        Column(
            Modifier
                .verticalScroll(rememberScrollState())
                .padding(bottom = 12.dp),
        ) {
            SheetTitle(
                stringResource(R.string.player_prints_title),
                modifier = Modifier.combinedClickable(
                    onClick = {},
                    onLongClick = { debugVisible = !debugVisible },
                ),
                onDismiss = { vm.hidePrintSheet() },
            )
            // The start budget's proof (§5 P5): route-open → first-frame, measured on this
            // device. Absent until the first start lands — a switch mid-scene must not
            // overwrite it, so the ViewModel only records genuine starts.
            // Dev-cleanup (Nov 2026, F1): a start-timing stat is an owner diagnostic, not
            // viewer copy — it shows only behind the same long-press gate as the
            // failover log below.
            if (debugVisible) {
                state.lastFirstFrameMs?.let { firstFrameMs ->
                    Text(
                        stringResource(
                            R.string.player_first_frame,
                            StartDeadline.formatSeconds(firstFrameMs),
                        ),
                        color = Color.White.copy(alpha = 0.6f),
                        fontSize = brandSp(12),
                        modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp),
                    )
                }
            }
            state.bundle?.renditions?.forEach { r ->
                val active = r.rank == state.activeRendition?.rank
                // PL-6: the row names the quality and the format, and marks the
                // print that is playing. The rank is debug — it shows only
                // behind the long-press above. Hate-audit H12/H17: the rows
                // are tappable now — the sheet is "Switch source", and a tap
                // loads that print at the current position; the HLS tag is
                // gone (jargon — the quality label is enough). The row is a
                // SwitchSourceRow (Stitch popups mockup): the file's real
                // size when the bundle knows it, a small grey "Playing" pill
                // on the print that is playing, and the jade check.
                val rowText = buildString {
                    append(r.displayLabel())
                    if (debugVisible) append("  ·  #").append(r.rank)
                }
                SwitchSourceRow(
                    title = rowText,
                    sizeText = r.print.sizeBytes.takeIf { it > 0 }?.let { QualityOption.formatBytes(it) },
                    playing = active,
                    onClick = { vm.switchRendition(r) },
                )
            }
            // The note the header used to carry, as the mockup's footer:
            // switching keeps the viewer's place. It sits right under the
            // source rows, before the chapters and the debug sections.
            Text(
                stringResource(R.string.player_switch_keeps_place),
                color = Color.White.copy(alpha = 0.6f),
                fontSize = brandSp(12),
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
            )
            // Chapters (plan §5 step 11): the pack's episode boundaries as rows that
            // seek on tap. Absent for a single-episode file — no boundaries, no list.
            // The ticks come from the same pure function the scrubber draws, so the
            // two can never disagree about where a chapter starts.
            val chapters = remember(state.activeRendition?.coverage?.episodes, state.durationMs) {
                chapterTicks(state.activeRendition?.coverage?.episodes.orEmpty(), state.durationMs)
            }
            if (chapters.isNotEmpty()) {
                Spacer(Modifier.height(10.dp))
                SheetSection(stringResource(R.string.player_chapters_title))
                chapters.forEach { tick ->
                    SheetRow(label = stringResource(R.string.player_chapter_row, tick.title, tick.offsetMs.formatTime())) {
                        vm.hidePrintSheet()
                        vm.seekTo(tick.offsetMs)
                    }
                }
            }
            // PL-6: the failover log and the policy are debug — a viewer needs to
            // know which print is playing, not the ladder it climbed. They show
            // only behind the long-press on the "Prints" title.
            if (debugVisible && state.failoverLog.isNotEmpty()) {
                Spacer(Modifier.height(10.dp))
                SheetSection(stringResource(R.string.player_failover_log))
                state.failoverLog.forEach { record ->
                    Text(
                        stringResource(
                            R.string.player_failover_record,
                            record.rank,
                            record.label,
                            record.reason,
                            record.action,
                        ),
                        color = Color.White.copy(alpha = 0.7f),
                        fontSize = brandSp(12),
                        modifier = Modifier.padding(horizontal = 16.dp, vertical = 2.dp),
                    )
                }
            }
            Spacer(Modifier.height(6.dp))
            SheetRow(label = stringResource(R.string.player_play_from_row)) { vm.showPlayFromDialog() }
            if (state.canSwitchQuality) {
                SheetRow(label = stringResource(R.string.player_change_quality, state.qualityLabel)) {
                    vm.hidePrintSheet()
                    vm.showQualitySheet()
                }
            }
            SheetRow(label = stringResource(R.string.player_calibrate_row)) { vm.openCalibration() }
            SheetRow(label = stringResource(R.string.player_retry_row)) { vm.retryCurrentCandidates() }
            SheetRow(label = stringResource(R.string.player_open_external_row)) { vm.openWithExternalPlayer() }
        }
    }
}

/**
 * A sheet's title row — the name on the left, and an X on the right
 * where the sheet takes one (speed, sleep, switch-source: the Stitch
 * sheets all carry it). Sheets without an X (subtitle, tracks, quality,
 * more) pass nothing and look exactly as before. The caller's modifier
 * (the switch-source sheet's long-press debug toggle) stays on the
 * title text, not the X.
 */
@Composable
private fun SheetTitle(text: String, modifier: Modifier = Modifier, onDismiss: (() -> Unit)? = null) {
    Row(
        Modifier.padding(horizontal = 16.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            text,
            color = Color.White,
            fontSize = brandSp(16),
            fontWeight = FontWeight.SemiBold,
            modifier = Modifier.weight(1f).then(modifier),
        )
        if (onDismiss != null) {
            IconButton(onClick = onDismiss, modifier = Modifier.size(MinControlTarget)) {
                Icon(
                    painterResource(R.drawable.ic_action_close),
                    stringResource(R.string.player_close),
                    tint = Color.White.copy(alpha = 0.7f),
                    // Spacious pass: the dismiss is a full 48dp target
                    // with a 24dp glyph — the old 32dp button was the
                    // sub-48dp target this pass fixes.
                    modifier = Modifier.size(24.dp),
                )
            }
        }
    }
}

/**
 * MX idea #8 — the equalizer sheet. One on/off row, the five named
 * presets, and five band sliders (−12..+12 dB, 1 dB steps). Every move
 * applies live through the ViewModel and is persisted, so the mix
 * survives the next episode and the next session. A slider move off a
 * preset becomes Custom; tapping a preset re-enables the EQ.
 *
 * Kids Lock: this sheet is only reachable from the More sheet, and the
 * whole chrome (More button included) is not composed while the player
 * is locked, so the EQ inherits the gate — there is no separate lock
 * check here.
 */
@Composable
internal fun EqSheet(state: PlayerUiState, vm: PlayerViewModel) {
    PlayerSheet(onDismiss = { vm.hideEqSheet() }) {
        Column(
            Modifier
                .verticalScroll(rememberScrollState())
                .padding(bottom = 12.dp),
        ) {
            SheetTitle(stringResource(R.string.player_equalizer), onDismiss = { vm.hideEqSheet() })
            val switchHaptics = LocalHapticFeedback.current
            Row(Modifier.padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(
                    stringResource(
                        if (state.eqState.enabled) R.string.player_eq_on else R.string.player_eq_off,
                    ),
                    color = Color.White,
                    fontSize = brandSp(14),
                    modifier = Modifier.weight(1f),
                )
                Switch(
                    checked = state.eqState.enabled,
                    onCheckedChange = {
                        switchHaptics.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                        vm.setEqEnabled(it)
                    },
                    thumbContent = if (state.eqState.enabled) {
                        { Icon(painter = painterResource(R.drawable.ic_action_check), contentDescription = null, modifier = Modifier.size(SwitchDefaults.IconSize)) }
                    } else null,
                )
            }
            Spacer(Modifier.height(8.dp))
            SheetSection(stringResource(R.string.player_eq_presets_title))
            EqPresets.ALL.forEach { preset ->
                SheetRow(
                    label = eqPresetLabel(preset.id),
                    selected = state.eqState.presetId == preset.id,
                ) { vm.setEqPreset(preset.id) }
            }
            Spacer(Modifier.height(8.dp))
            SheetSection(stringResource(R.string.player_eq_bands_title))
            state.eqState.gainsDb.forEachIndexed { index, gain ->
                Row(
                    Modifier.padding(horizontal = 16.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        stringResource(eqBandLabelRes(index)),
                        color = Color.White,
                        fontSize = brandSp(14),
                        modifier = Modifier.weight(1f),
                    )
                    Text(
                        stringResource(R.string.player_eq_gain, gain.roundToInt()),
                        color = Color.White.copy(alpha = 0.6f),
                        fontSize = brandSp(12),
                    )
                }
                Slider(
                    value = gain,
                    onValueChange = { vm.setEqBandGain(index, it) },
                    valueRange = EQ_GAIN_MIN_DB..EQ_GAIN_MAX_DB,
                    // 24 dB of travel in 1 dB steps.
                    steps = 23,
                    modifier = Modifier.padding(horizontal = 16.dp),
                )
            }
        }
    }
}

/** The preset's display name, by id; anything unrecognised reads Custom. */
@Composable
private fun eqPresetLabel(presetId: String): String = when (presetId) {
    EqPresets.FLAT.id -> stringResource(R.string.player_eq_preset_flat)
    EqPresets.NORMAL.id -> stringResource(R.string.player_eq_preset_normal)
    EqPresets.BASS_BOOST.id -> stringResource(R.string.player_eq_preset_bass)
    EqPresets.TREBLE_BOOST.id -> stringResource(R.string.player_eq_preset_treble)
    EqPresets.VOCAL.id -> stringResource(R.string.player_eq_preset_vocal)
    else -> stringResource(R.string.player_eq_preset_custom)
}

/** The band's frequency label, by index into the five EQ bands. */
private fun eqBandLabelRes(index: Int): Int = when (index) {
    0 -> R.string.player_eq_band_60
    1 -> R.string.player_eq_band_230
    2 -> R.string.player_eq_band_910
    3 -> R.string.player_eq_band_3600
    else -> R.string.player_eq_band_14000
}

/**
 * A section break inside a sheet — 12sp, Semibold, dimmed — where a second
 * SheetTitle would shout with the same weight as the sheet's own title.
 * Sheet titles name the sheet; sections organise what is inside it.
 */
@Composable
private fun SheetSection(text: String, modifier: Modifier = Modifier) {
    Text(
        text,
        color = Color.White.copy(alpha = 0.6f),
        fontSize = brandSp(12),
        fontWeight = FontWeight.SemiBold,
        modifier = modifier.padding(start = 16.dp, end = 16.dp, top = 12.dp, bottom = 4.dp),
    )
}

/**
 * Spacious pass — the one sheet row, unified on the [QualityRow] pattern:
 * heightIn(min = 48dp) with 12dp vertical padding, so every row across
 * More / Speed / Sleep / Tracks is 48dp instead of the ListItem's 56dp.
 * A selected row is filled, not just green text; a disabled row stays
 * visible and simply does not consume the press.
 */
@Composable
private fun SheetRow(label: String, selected: Boolean = false, enabled: Boolean = true, onClick: () -> Unit) {
    Row(
        Modifier
            .fillMaxWidth()
            .padding(horizontal = 4.dp)
            .background(
                if (selected) RaddCurrent500.copy(alpha = 0.15f) else Color.Transparent,
                MaterialTheme.shapes.small,
            )
            .then(if (enabled) Modifier.clickableNoRipple(onClick) else Modifier)
            .heightIn(min = MinControlTarget)
            .padding(horizontal = 12.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (selected) {
            Icon(
                painter = painterResource(R.drawable.ic_action_check),
                contentDescription = null,
                tint = RaddCurrent500,
                modifier = Modifier.size(18.dp),
            )
            Spacer(Modifier.width(8.dp))
        }
        Text(
            label,
            color = when {
                selected -> RaddCurrent500
                !enabled -> Color.White.copy(alpha = 0.4f)
                else -> Color.White
            },
            fontSize = brandSp(14),
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f),
        )
    }
}

/** One cell of a [SheetSegmentedRow]: label, selected state, tap. */
private data class SheetSegmentedCell(
    val label: String,
    val selected: Boolean,
    val onClick: () -> Unit,
)

/**
 * Spacious pass — one 48dp segmented row: N equal cells, each a 48dp tap
 * target, the selected one jade-filled with a check (the QualityRow
 * language). The Speed grid (3×2), the Sleep presets (4 across) and the
 * Font/Edge pickers (3 across) all ride it.
 */
@Composable
private fun SheetSegmentedRow(cells: List<SheetSegmentedCell>) {
    Row(
        Modifier
            .fillMaxWidth()
            .padding(horizontal = 4.dp)
            .heightIn(min = MinControlTarget),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        cells.forEach { cell ->
            Row(
                Modifier
                    .weight(1f)
                    .heightIn(min = MinControlTarget)
                    .background(
                        if (cell.selected) RaddCurrent500.copy(alpha = 0.15f) else Color.Transparent,
                        MaterialTheme.shapes.small,
                    )
                    .clickableNoRipple(cell.onClick)
                    .padding(horizontal = 4.dp),
                horizontalArrangement = Arrangement.Center,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                if (cell.selected) {
                    Icon(
                        painter = painterResource(R.drawable.ic_action_check),
                        contentDescription = null,
                        tint = RaddCurrent500,
                        modifier = Modifier.size(18.dp),
                    )
                    Spacer(Modifier.width(4.dp))
                }
                Text(
                    cell.label,
                    color = if (cell.selected) RaddCurrent500 else Color.White,
                    fontSize = brandSp(14),
                    fontWeight = if (cell.selected) FontWeight.SemiBold else FontWeight.Normal,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
    }
}

/** One half-width 48dp cell of a grouped row (frame-step, ±10s). */
@Composable
private fun SheetCell(label: String, onClick: () -> Unit, modifier: Modifier = Modifier) {
    Row(
        modifier
            .clickableNoRipple(onClick)
            .heightIn(min = MinControlTarget)
            .padding(horizontal = 12.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            label,
            color = Color.White,
            fontSize = brandSp(14),
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

/**
 * Spacious pass — two half-width 48dp cells in ONE row, so a scattered
 * pair (frame-step back/forward, ±10s) takes one row instead of two.
 * Every cell keeps its own action; nothing moves deeper.
 */
@Composable
private fun SheetTwoCells(
    leftLabel: String,
    onLeft: () -> Unit,
    rightLabel: String,
    onRight: () -> Unit,
) {
    Row(
        Modifier
            .fillMaxWidth()
            .padding(horizontal = 4.dp)
            .heightIn(min = MinControlTarget),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        SheetCell(label = leftLabel, onClick = onLeft, modifier = Modifier.weight(1f))
        SheetCell(label = rightLabel, onClick = onRight, modifier = Modifier.weight(1f))
    }
}

/**
 * Spacious pass — two toggle cells in ONE 48dp row (label + Switch each),
 * for the Tracks sheet's Stereo + Audio-only pair. Labels may wrap to
 * two 12sp lines and still fit the 48dp row.
 */
@Composable
private fun SheetTogglePair(
    leftLabel: String,
    leftChecked: Boolean,
    onLeftChange: (Boolean) -> Unit,
    rightLabel: String,
    rightChecked: Boolean,
    onRightChange: (Boolean) -> Unit,
) {
    Row(
        Modifier
            .fillMaxWidth()
            .heightIn(min = MinControlTarget)
            .padding(horizontal = 16.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            leftLabel,
            color = Color.White,
            fontSize = brandSp(12),
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f),
        )
        Switch(
            checked = leftChecked,
            onCheckedChange = onLeftChange,
            thumbContent = if (leftChecked) {
                { Icon(painter = painterResource(R.drawable.ic_action_check), contentDescription = null, modifier = Modifier.size(SwitchDefaults.IconSize)) }
            } else null,
        )
        Spacer(Modifier.width(16.dp))
        Text(
            rightLabel,
            color = Color.White,
            fontSize = brandSp(12),
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f),
        )
        Switch(
            checked = rightChecked,
            onCheckedChange = onRightChange,
            thumbContent = if (rightChecked) {
                { Icon(painter = painterResource(R.drawable.ic_action_check), contentDescription = null, modifier = Modifier.size(SwitchDefaults.IconSize)) }
            } else null,
        )
    }
}
