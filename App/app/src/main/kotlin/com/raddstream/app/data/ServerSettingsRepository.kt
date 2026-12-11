package com.raddstream.app.data

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.core.handlers.ReplaceFileCorruptionHandler
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.doublePreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.emptyPreferences
import androidx.datastore.preferences.core.floatPreferencesKey
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.longPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.core.stringSetPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import com.raddstream.app.brand.Brand
import com.raddstream.app.data.probe.ProbeConfig
import com.raddstream.app.data.probe.ProbeFrequency
import com.raddstream.app.data.probe.ProbeSettingsSource
import com.raddstream.app.network.models.AccountEntitlement
import com.raddstream.app.network.models.PanelDisclaimer
import com.raddstream.app.network.models.PanelTheme
import com.raddstream.app.player.SubtitleColor
import com.raddstream.app.player.SubtitleEdge
import com.raddstream.app.player.SubtitleFont
import com.raddstream.app.player.SubtitleUiSettings
import com.raddstream.app.player.audio.EqState
import dagger.hilt.android.qualifiers.ApplicationContext
import java.util.concurrent.atomic.AtomicBoolean
import javax.inject.Inject
import javax.inject.Singleton
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch

// 1-22 (Dec 2026): a torn settings file resets to defaults instead of
// killing the app on launch. Build 2661 crashed on EVERY launch after the
// first local-file playback — splash, then "Radd keeps stopping" — because
// a hard kill at player exit, plausibly mid-write, tore this file, and the
// three MainActivity collects had no guard. The handler replaces a corrupt
// file with empty preferences, so every reader sees the fresh-install
// defaults instead of a CorruptionException. No migration, no schema change.
// (The logcat was never captured — Revyl has no terminal/adb — so this
// pins the investigator's hypothesis, which fits every observed fact, not
// a log-confirmed stack.)
// The handler is a named value (not an inline lambda) so
// ServerSettingsCorruptionTest can pin it: the test builds a fresh
// DataStore over a corrupted scratch file with exactly this handler.
internal val settingsCorruptionHandler = ReplaceFileCorruptionHandler { emptyPreferences() }

/**
 * One boolean preference as a flow that emits only on a real change.
 * DataStore re-emits the whole map on every edit — including edits to
 * unrelated keys — so a plain `map` reports the same value again and
 * again, and any collector that rebuilds work per emission (the Browse
 * and Search Pagers ride [ServerSettingsRepository.kidsModeActive])
 * rebuilds it for nothing. Internal so a test can pin the suppression
 * without the process-wide settings store.
 */
internal fun Flow<Preferences>.distinctBoolean(
    key: Preferences.Key<Boolean>,
    default: Boolean,
): Flow<Boolean> = map { preferences -> preferences[key] ?: default }
    .distinctUntilChanged()

private val Context.serverSettingsDataStore by preferencesDataStore(
    name = "radd_stream_settings",
    corruptionHandler = settingsCorruptionHandler,
)

@Singleton
class ServerSettingsRepository @Inject constructor(
    @ApplicationContext private val context: Context,
) : ProbeSettingsSource {
    private val dataStore: DataStore<Preferences> = context.serverSettingsDataStore

    /**
     * The Keystore key the sync key is encrypted with, loaded once per
     * process. Null below API 23 or when the Keystore refuses — the sync
     * key is then stored in plaintext and the limitation is documented on
     * the card that creates it, rather than failing a sign-in over storage.
     */
    private val syncKeyKey by lazy { SyncKeyCrypto.loadOrCreateKey(context) }

    /** App-lifetime scope for the one fire-and-forget write this class does: the
     * legacy-plaintext migration (see [syncKey]). */
    private val ioScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val legacyMigrationStarted = AtomicBoolean(false)

    /**
     * The server this install talks to: the person's own choice if they made one,
     * otherwise the address the brand file ships. Returning the brand default here — rather
     * than special-casing "no saved value" in every caller — is what makes a fresh install
     * open on real content instead of on a setup form; an unbranded build still yields null
     * and the app still opens on Setup.
     */
    val serverUrl: Flow<String?> = dataStore.data.map { preferences ->
        preferences[SERVER_URL_KEY]?.takeIf { it.isNotBlank() }
            ?: Brand.defaultServerUrl.takeIf { it.isNotBlank() }
    }

    /**
     * Whether this install ever chose a server: a saved key, as opposed to the address
     * the brand file ships. The [serverUrl] flow returns the shipped default when
     * nothing is saved, so a caller that needs to know "fresh install, never
     * connected" cannot read it off that flow — it asks here. A fresh install's
     * silent connect (see StartupRouting) runs exactly once, on this answer.
     */
    val hasSavedServerUrl: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[SERVER_URL_KEY] != null
    }

    suspend fun saveServerUrl(url: String) {
        dataStore.edit { preferences -> preferences[SERVER_URL_KEY] = url }
    }

    /**
     * The user's audio level, 0..2 where 1.0 is untouched. Persisted because it is a
     * preference, not a gesture: a viewer who mixes their device once should not have to
     * mix it again after every episode. [DEFAULT_AUDIO_BOOST] is the anchor, so a fresh
     * install changes nothing on its own.
     */
    val audioBoostLevel: Flow<Float> = dataStore.data.map { preferences ->
        preferences[AUDIO_BOOST_LEVEL_KEY] ?: DEFAULT_AUDIO_BOOST
    }

    suspend fun saveAudioBoostLevel(level: Float) {
        val safe = if (level.isFinite()) level.coerceIn(0f, MAX_AUDIO_BOOST) else DEFAULT_AUDIO_BOOST
        dataStore.edit { preferences -> preferences[AUDIO_BOOST_LEVEL_KEY] = safe }
    }

    /**
     * The equalizer state (MX idea #8), stored as one string
     * (`EqState.serialize`: `on|off:preset:g1,g2,g3,g4,g5`). Persisted
     * because it is a preference, not a gesture — the same reason the
     * audio level is: a viewer who mixes once should not have to mix
     * again after every episode. A value no parser understands reads back
     * as [EqState.DEFAULT] (see [EqState.parse]), never as a crash.
     */
    val eqState: Flow<EqState> = dataStore.data.map { preferences ->
        EqState.parse(preferences[EQ_STATE_KEY])
    }

    suspend fun saveEqState(state: EqState) {
        dataStore.edit { preferences -> preferences[EQ_STATE_KEY] = state.serialize() }
    }

    /**
     * Preferred audio language as the user spelled it (BCP-47 tag or an English name);
     * null means "never set" — the region's default applies (see
     * [com.raddstream.app.player.LanguageDefaults]), so a Hindi viewer is never left to
     * the player's device-locale guess. The literal "Player default" is the explicit
     * "leave it to the player" pick, stored as a word so it is never mistaken for never-set.
     */
    val preferredAudioLanguage: Flow<String?> = dataStore.data.map { preferences ->
        preferences[PREFERRED_AUDIO_LANGUAGE_KEY]
    }

    suspend fun savePreferredAudioLanguage(language: String?) {
        val clean = language?.trim()?.takeIf { it.isNotEmpty() }
        dataStore.edit { preferences ->
            if (clean == null) preferences.remove(PREFERRED_AUDIO_LANGUAGE_KEY)
            else preferences[PREFERRED_AUDIO_LANGUAGE_KEY] = clean
        }
    }

    /**
     * The viewer's regional-dub preference: [UserRegion.DESI_DUBS] (the default for this
     * catalog's audience), [UserRegion.EAST_ASIAN] or [UserRegion.INTERNATIONAL].
     *
     * It changes what the release selector leads with, not what the app will play: a
     * `desi_dubs` viewer sees Hindi/Urdu/dual-audio prints first, while every other region
     * keeps the server's quality ordering. An unreadable stored value is [UserRegion.DEFAULT].
     */
    val userRegion: Flow<String> = dataStore.data.map { preferences ->
        UserRegion.normalize(preferences[USER_REGION_KEY])
    }

    /**
     * Whether the viewer has actually been asked. [userRegion] always answers something
     * ([UserRegion.DEFAULT] for a viewer who never chose), so first-run routing cannot tell
     * "the default" from "nobody answered" without this.
     */
    val regionChoiceRecorded: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[REGION_RECORDED_KEY] == true
    }

    /**
     * The onboarding answer as ONE write: the region, the two language defaults it implies,
     * and the record that the question was asked.
     *
     * One `edit` matters here — four separate writes would let a process death between them
     * leave a viewer tagged `desi_dubs` while the player still prefers English, which is a
     * state no card on that screen described. A null language removes the preference rather
     * than storing a word for it, matching what Settings does when it picks its own default.
     */
    suspend fun saveRegionChoice(region: String, audioLanguage: String?, subtitleLanguage: String?) {
        val cleanAudio = audioLanguage?.trim()?.takeIf { it.isNotEmpty() }
        val cleanSubtitle = subtitleLanguage?.trim()?.takeIf { it.isNotEmpty() && it != SUBTITLE_OFF }
        dataStore.edit { preferences ->
            preferences[USER_REGION_KEY] = UserRegion.normalize(region)
            if (cleanAudio == null) preferences.remove(PREFERRED_AUDIO_LANGUAGE_KEY)
            else preferences[PREFERRED_AUDIO_LANGUAGE_KEY] = cleanAudio
            if (cleanSubtitle == null) preferences.remove(PREFERRED_SUBTITLE_LANGUAGE_KEY)
            else preferences[PREFERRED_SUBTITLE_LANGUAGE_KEY] = cleanSubtitle
            preferences[REGION_RECORDED_KEY] = true
        }
    }

    /**
     * The one opt-in that exposes anything: whether kept files may be read over the local network.
     * Persisted because it is a standing decision, not a session gesture — a viewer who turns it on
     * for an evening expects it still on until they turn it off, and the [com.raddstream.app.share.LanShareRunner]
     * reacts to this exact flow. Default is deliberately OFF: nothing binds a socket until the user
     * says so.
     */
    val lanShareEnabled: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[LAN_SHARE_ENABLED_KEY] ?: false
    }

    suspend fun saveLanShareEnabled(enabled: Boolean) {
        dataStore.edit { preferences -> preferences[LAN_SHARE_ENABLED_KEY] = enabled }
    }

    /**
     * The queries this install has searched, newest first, capped at
     * [SEARCH_RECENTS_MAX]. Persisted because a recents rail that empties on every restart
     * is not a history — it is a list of what this process happened to type. Stored as one
     * separator-joined string rather than a string set: recency is the whole point, and a
     * `Set` cannot preserve it.
     */
    val searchRecents: Flow<List<String>> = dataStore.data.map { preferences ->
        decodeSearchRecents(preferences[SEARCH_RECENTS_KEY])
    }

    suspend fun saveSearchRecents(recents: List<String>) {
        val normalized = normalizeSearchRecents(recents)
        dataStore.edit { preferences ->
            if (normalized.isEmpty()) preferences.remove(SEARCH_RECENTS_KEY)
            else preferences[SEARCH_RECENTS_KEY] = normalized.joinToString(SEARCH_RECENTS_SEPARATOR)
        }
    }

    /**
     * SE-2 (round 2): the filter combinations this install kept, oldest
     * first. Persisted because a saved filter that empties on every restart
     * is not a kept filter. Stored as one separator-joined string of
     * encoded filters (see SavedSearchFilter in the search ViewModel):
     * one encoded filter per entry, joined by U+001F — the same separator
     * the recents use, and safe here because an encoded filter never
     * contains it (its field separator is U+001E). The ViewModel owns the
     * cap ([MaxSavedFilters]) and the encode/decode; this store keeps
     * exactly what it is given, and an empty list clears the key.
     */
    val savedSearchFilters: Flow<List<String>> = dataStore.data.map { preferences ->
        preferences[SAVED_SEARCH_FILTERS_KEY]
            ?.split(SAVED_SEARCH_FILTERS_SEPARATOR)
            ?.filter { it.isNotEmpty() }
            ?: emptyList()
    }

    suspend fun saveSavedSearchFilters(encoded: List<String>) {
        val cleaned = encoded.filter { it.isNotEmpty() }.distinct()
        dataStore.edit { preferences ->
            if (cleaned.isEmpty()) preferences.remove(SAVED_SEARCH_FILTERS_KEY)
            else preferences[SAVED_SEARCH_FILTERS_KEY] = cleaned.joinToString(SAVED_SEARCH_FILTERS_SEPARATOR)
        }
    }

    /**
     * The sync account's key, or null when this install is signed out — which is the
     * default and stays the default until the viewer presses the button.
     *
     * The key lives in this app's own private DataStore file and nowhere else: not in a
     * database that gets exported, not in a share, never in a log — and since the
     * security release, not in plaintext either. What is stored is
     * `SyncKeyCrypto`-encrypted with a Keystore-held key (API 23+); a stored value
     * the key cannot open is read as null, never as a crash, so a lost Keystore key
     * signs the install out instead of failing it. The value crosses the network as
     * a Bearer header over HTTPS to the shipped default, in the clear to a server the
     * viewer points at over plain HTTP — the account screen says which one is in use.
     *
     * Below API 23 there is no Keystore AES-GCM, so the key is stored in plaintext
     * there and the account card says so — the documented limitation, not a silent
     * one. A legacy plaintext value written before this release is returned once
     * and migrated in the background: the next read finds ciphertext.
     */
    val syncKey: Flow<String?> = dataStore.data.map { preferences ->
        val stored = preferences[SYNC_KEY_KEY]?.takeIf { it.isNotBlank() } ?: return@map null
        if (SyncKeyCrypto.isEncrypted(stored)) {
            val key = syncKeyKey ?: return@map null
            SyncKeyCrypto.decrypt(stored, key)
        } else {
            // Legacy plaintext from before this release: hand it back this
            // once, and encrypt it in the background so no plaintext key
            // remains in prefs after the first read.
            if (legacyMigrationStarted.compareAndSet(false, true)) {
                ioScope.launch { migrateLegacySyncKey(stored) }
            }
            stored
        }
    }

    suspend fun saveSyncKey(key: String?) {
        val clean = key?.trim()?.takeIf { it.isNotEmpty() }
        dataStore.edit { preferences ->
            if (clean == null) preferences.remove(SYNC_KEY_KEY)
            else preferences[SYNC_KEY_KEY] = syncKeyKey?.let { SyncKeyCrypto.encrypt(clean, it) } ?: clean
        }
    }

    /**
     * Encrypt a legacy plaintext key in place. Only rewrites when the stored
     * value is still the one this read saw — a sign-out or re-sign-in in
     * between wins, and this migration never resurrects a key the viewer
     * already removed. No Keystore key (below API 23) means no migration:
     * the plaintext stays, and the account card documents it.
     */
    private suspend fun migrateLegacySyncKey(plaintext: String) {
        val key = syncKeyKey ?: return
        val encrypted = SyncKeyCrypto.encrypt(plaintext, key)
        dataStore.edit { preferences ->
            if (preferences[SYNC_KEY_KEY] == plaintext) preferences[SYNC_KEY_KEY] = encrypted
        }
    }

    // ── The anonymous three-day trial ────────────────────────────────────────────
    //
    // Two numbers, not one: the seconds the SERVER said were left, and the instant this device
    // heard it. Keeping the pair is what lets the countdown survive a wrong wall clock — see
    // [com.raddstream.app.sync.DeviceTrial.secondsRemaining]. Storing `trial_expires_at` alone
    // would make a phone whose clock is a day fast lose a day nobody took from it.

    /** The trial's remaining seconds at the moment they were read; `0` means no trial recorded. */
    val trialSecondsRemaining: Flow<Double> = dataStore.data.map { preferences ->
        preferences[TRIAL_SECONDS_REMAINING_KEY] ?: 0.0
    }

    /** When this device read that answer, in epoch milliseconds. */
    val trialRecordedAtMs: Flow<Long> = dataStore.data.map { preferences ->
        preferences[TRIAL_RECORDED_AT_MS_KEY] ?: 0L
    }

    /**
     * Record one trial answer. Both values move together, always: a countdown stored without its
     * anchor would count down from whenever the anchor happened to be written.
     */
    suspend fun saveDeviceTrial(secondsRemaining: Double, recordedAtMs: Long) {
        dataStore.edit { preferences ->
            preferences[TRIAL_SECONDS_REMAINING_KEY] = secondsRemaining
            preferences[TRIAL_RECORDED_AT_MS_KEY] = recordedAtMs
        }
    }

    /**
     * True while a key this app minted silently has never been shown to the viewer.
     *
     * The anonymous route hands the plaintext exactly once, at the launch when nobody was looking
     * at a screen. Without this flag the app would have created an account whose only credential
     * can never be read again — and the Account card's existing sentence ("the full key was shown
     * once, when it was created") would be a lie about a key that was never shown at all. Cleared
     * when the viewer presses "Done showing this key".
     */
    val trialKeyUnseen: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[TRIAL_KEY_UNSEEN_KEY] ?: false
    }

    suspend fun saveTrialKeyUnseen(unseen: Boolean) {
        dataStore.edit { preferences ->
            if (unseen) preferences[TRIAL_KEY_UNSEEN_KEY] = true
            else preferences.remove(TRIAL_KEY_UNSEEN_KEY)
        }
    }

    /**
     * True once the viewer dismissed the Home trial note. Persisted, not session-only:
     * the note explains a one-time, three-day grant, and a viewer who dismissed it has
     * already read it — showing it again on every launch would nag about a trial that
     * is already understood. Written when the note is dismissed; the trial itself is
     * unaffected (the grant still counts down in the ledger).
     */
    val trialNoteDismissed: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[TRIAL_NOTE_DISMISSED_KEY] ?: false
    }

    suspend fun setTrialNoteDismissed(dismissed: Boolean) {
        dataStore.edit { preferences ->
            if (dismissed) preferences[TRIAL_NOTE_DISMISSED_KEY] = true
            else preferences.remove(TRIAL_NOTE_DISMISSED_KEY)
        }
    }

    /**
     * Gap A5: the last good Home as one JSON string (see
     * [com.raddstream.app.viewmodel.encodeHomeCache]). Written only after a
     * network load actually returned rows; a missing or corrupt value is
     * simply "no cache", never an error.
     */
    val homeCacheJson: Flow<String?> = dataStore.data.map { preferences ->
        preferences[HOME_CACHE_JSON_KEY]
    }

    suspend fun saveHomeCacheJson(json: String) {
        dataStore.edit { preferences -> preferences[HOME_CACHE_JSON_KEY] = json }
    }

    /**
     * Gap A6: true once the first-run "Pick 3 you like" card is done — three
     * picks made, or the viewer dismissed it. Persisted, so a finished card
     * never returns on the next launch.
     */
    val pickThreeDone: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[PICK_THREE_DONE_KEY] ?: false
    }

    suspend fun setPickThreeDone(done: Boolean) {
        dataStore.edit { preferences ->
            if (done) preferences[PICK_THREE_DONE_KEY] = true
            else preferences.remove(PICK_THREE_DONE_KEY)
        }
    }

    /**
     * Pick 3 (home review, Nov 2026): true once the redesigned card has
     * been displayed a single time. The card is a one-shot introduction —
     * it shows once, then never again, whether the viewer picked three,
     * dismissed it, or only scrolled past it. The done flag above still
     * retires it on dismiss / third pick; this flag retires it on sight.
     * Same shape as [pickThreeDone].
     */
    val pickThreeShown: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[PICK_THREE_SHOWN_KEY] ?: false
    }

    suspend fun setPickThreeShown(shown: Boolean) {
        dataStore.edit { preferences ->
            if (shown) preferences[PICK_THREE_SHOWN_KEY] = true
            else preferences.remove(PICK_THREE_SHOWN_KEY)
        }
    }

    /**
     * First-run (video audit #11, Nov 2026): true once the viewer has left
     * Home for the first time — navigated to any other destination. The
     * first-run "Pick 3 you like" card is an onboarding offer, so it may
     * only appear while this is false: once the viewer has moved past the
     * first Home screen, the onboarding window is closed and the card must
     * never interrupt a later visit or a later launch. Set from the nav
     * graph's leave-Home callback, never from Home alone, so a rotation
     * (same route) or a slow first load (still on Home) cannot close the
     * window early. Same shape as [pickThreeDone].
     */
    val onboardingSeen: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[ONBOARDING_SEEN_KEY] ?: false
    }

    suspend fun setOnboardingSeen(seen: Boolean) {
        dataStore.edit { preferences ->
            if (seen) preferences[ONBOARDING_SEEN_KEY] = true
            else preferences.remove(ONBOARDING_SEEN_KEY)
        }
    }

    /**
     * B5: true once this viewer has opened a title detail or started a
     * playback — the first browse or play. The first-run "Pick 3 you like"
     * card used to wait for it, so a brand-new viewer met the catalog
     * first and the card only after they had looked at something — but
     * that wait is exactly what pushed the card to mid-session (video
     * audit #11: it appeared only after the viewer came back from Live
     * TV). The card no longer reads this flag; it is kept as the
     * first-browse signal itself, written from the detail and player
     * choke points. Persisted, so one browse records it for good.
     */
    val firstBrowseDone: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[FIRST_BROWSE_DONE_KEY] ?: false
    }

    suspend fun setFirstBrowseDone(done: Boolean) {
        dataStore.edit { preferences ->
            if (done) preferences[FIRST_BROWSE_DONE_KEY] = true
            else preferences.remove(FIRST_BROWSE_DONE_KEY)
        }
    }

    /**
     * Player defaults (plan §5 step 10, P36): the viewer's own switches, not the
     * operator's. Autoplay-next defaults ON (plan D4, Netflix's default) — the switch
     * in Settings is the promise, and the player reads this flow before advancing.
     * Autoplay-previews defaults ON, matching the hero carousel's own default; it gates
     * the Home hero, never a video. Default quality defaults to "auto" — the same word
     * the ladder uses ([com.raddstream.app.player.LadderForScope.AUTO]) — and a fixed
     * band only applies when the viewer picked a rung themselves, never by guessing.
     */
    val autoplayNext: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[AUTOPLAY_NEXT_KEY] ?: true
    }

    suspend fun saveAutoplayNext(enabled: Boolean) {
        dataStore.edit { preferences ->
            preferences[AUTOPLAY_NEXT_KEY] = enabled
        }
    }

    val autoplayPreviews: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[AUTOPLAY_PREVIEWS_KEY] ?: true
    }

    suspend fun saveAutoplayPreviews(enabled: Boolean) {
        dataStore.edit { preferences ->
            preferences[AUTOPLAY_PREVIEWS_KEY] = enabled
        }
    }

    val defaultQuality: Flow<String> = dataStore.data.map { preferences ->
        preferences[DEFAULT_QUALITY_KEY]?.takeIf { it.isNotBlank() } ?: "auto"
    }

    /**
     * True once the viewer has picked a default quality in Settings — any rung,
     * "Auto" included. The player needs this apart from [defaultQuality]: "auto"
     * means both "never picked" and "picked Auto", and only the first starts
     * playback at 480p.
     */
    val defaultQualitySet: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences.contains(DEFAULT_QUALITY_KEY)
    }

    suspend fun saveDefaultQuality(band: String) {
        dataStore.edit { preferences ->
            preferences[DEFAULT_QUALITY_KEY] = band
        }
    }

    /** Drop the trial state with the credential: a signed-out device has no clock to show. */
    suspend fun clearDeviceTrial() {
        dataStore.edit { preferences ->
            preferences.remove(TRIAL_SECONDS_REMAINING_KEY)
            preferences.remove(TRIAL_RECORDED_AT_MS_KEY)
            preferences.remove(TRIAL_KEY_UNSEEN_KEY)
        }
    }

    /**
     * What the viewer typed about themselves, shown on the account card and nowhere else.
     *
     * This is display data, deliberately kept beside the key it describes and kept separate from
     * it: it is never hashed, never sent, and read by nothing that decides whether a request is
     * allowed. A mobile number identifies a person to their friends; it authenticates nobody, and
     * an earlier build of this app treated it as if it did. See
     * [com.raddstream.app.sync.SyncContract.accountLabel] for the rule that turns typed text into
     * this value, and [com.raddstream.app.sync.SyncContract.quickLoginKey] for the fact that it is
     * not an input to it.
     */
    val accountLabel: Flow<String?> = dataStore.data.map { preferences ->
        preferences[ACCOUNT_LABEL_KEY]?.takeIf { it.isNotBlank() }
    }

    suspend fun saveAccountLabel(label: String?) {
        val clean = label?.trim()?.takeIf { it.isNotEmpty() }
        dataStore.edit { preferences ->
            if (clean == null) preferences.remove(ACCOUNT_LABEL_KEY)
            else preferences[ACCOUNT_LABEL_KEY] = clean
        }
    }

    // ── The operator's remote switches ──────────────────────────────────────────
    //
    // Mirrored into DataStore rather than sampled from the network in every screen: the last
    // body we actually received is what the app obeys, so a dead server on launch leaves the
    // previous answer in force instead of silently reopening a catalog under maintenance.
    // Every one defaults to the app's historical behaviour (no maintenance, feature on).

    /** True while the operator has put the whole catalog behind a maintenance notice. */
    val maintenanceMode: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[MAINTENANCE_MODE_KEY] ?: false
    }

    /** Operator switch for background downloads; on unless the server says otherwise. */
    val downloadsFeatureEnabled: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[FEATURE_DOWNLOADS_KEY] ?: true
    }

    /** Operator switch for LAN sharing; on unless the server says otherwise. */
    val sharingFeatureEnabled: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[FEATURE_SHARING_KEY] ?: true
    }

    /** Operator switch for catalog search; on unless the server says otherwise. */
    val searchFeatureEnabled: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[FEATURE_SEARCH_KEY] ?: true
    }

    /**
     * Operator switch for Ghost/cinema mode; on unless the server says otherwise. It is the
     * only one of these that hides chrome rather than a feature, and an operator who turns it
     * off is saying this build must always show its controls — so the player obeys it even for
     * a viewer whose own saved choice was cinema.
     */
    val pureCinemaFeatureEnabled: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[FEATURE_PURE_CINEMA_KEY] ?: true
    }

    /**
     * MX #9 — operator switch for Cast; on unless the server says otherwise.
     * Mirrored from `flags.chromecast` by [RemoteConfigWatcher], the
     * pureCinema pattern exactly. When off, the player hides the Cast
     * button and a session live at the time ends (see the service's
     * castAllowed collection).
     */
    val castFeatureEnabled: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[FEATURE_CAST_KEY] ?: true
    }

    /**
     * The four feature switches as one snapshot, for anything that has to hide or allow several
     * entry points at once. See [RemoteFeatures] for why the board travels as one object.
     */
    val remoteFeatures: Flow<RemoteFeatures> = combine(
        downloadsFeatureEnabled,
        sharingFeatureEnabled,
        searchFeatureEnabled,
        pureCinemaFeatureEnabled,
        castFeatureEnabled,
    ) { downloads, sharing, search, pureCinema, cast ->
        RemoteFeatures(
            downloads = downloads,
            sharing = sharing,
            search = search,
            pureCinema = pureCinema,
            cast = cast,
        )
    }

    /**
     * Whether the operator has chosen to charge VIP for 1080p/4K. On until the server says
     * off — the fail-closed mirror of the server's own gate, which is seeded ON
     * (`Fast_Fetch/api_v2.py::_gate_is_on`) and live ON: a deployment that never fetched
     * remote config yet must not offer a free viewer rungs the server will 402 at press
     * time (Salaar, 2026-11-12 — the client-built ladder's Auto pointed at 2160p while
     * the gate was still at its old off default, and the player burned its whole start
     * budget on copies that cannot play). The watcher overwrites this on the first
     * fetched body either way, so `false` here means the server positively said off.
     */
    val qualityGateEnabled: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[FEATURE_QUALITY_GATE_KEY] ?: true
    }

    /**
     * Operator switch for the three capped ad surfaces. Off unless the server says on, for the
     * same reason [qualityGateEnabled] is: an ad is not a feature a viewer already had, so a
     * deployment that never published the key must keep showing them nothing rather than
     * discovering a surface this app only knows how to cap.
     *
     * [com.raddstream.app.player.AdCadenceGovernor] reads this on every ask, which is what makes
     * flipping it off take effect inside the current window instead of after it expires.
     */
    val adsEnabled: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[FEATURE_ADS_KEY] ?: false
    }

    /**
     * Record one received remote-config body. A single write keeps the switches from a
     * torn refresh; the caller ([com.raddstream.app.data.RemoteConfigWatcher]) writes only
     * after a successful, fully decoded response.
     */
    suspend fun saveRemoteFlags(
        maintenanceMode: Boolean,
        downloadsEnabled: Boolean,
        sharingEnabled: Boolean,
        searchEnabled: Boolean,
        pureCinemaEnabled: Boolean,
        qualityGateEnabled: Boolean,
        adsEnabled: Boolean,
        castEnabled: Boolean,
    ) {
        dataStore.edit { preferences ->
            preferences[MAINTENANCE_MODE_KEY] = maintenanceMode
            preferences[FEATURE_DOWNLOADS_KEY] = downloadsEnabled
            preferences[FEATURE_SHARING_KEY] = sharingEnabled
            preferences[FEATURE_SEARCH_KEY] = searchEnabled
            preferences[FEATURE_PURE_CINEMA_KEY] = pureCinemaEnabled
            preferences[FEATURE_QUALITY_GATE_KEY] = qualityGateEnabled
            preferences[FEATURE_ADS_KEY] = adsEnabled
            preferences[FEATURE_CAST_KEY] = castEnabled
        }
    }

    /**
     * The operator's theme, mirrored the same way as the remote switches above:
     * the last body we actually received is what the app paints, so a dead
     * server on launch leaves the previous theme in force. Every field
     * defaults to the app this build has always shipped (dark, brand accent,
     * hero on, 6 slides).
     */
    val themeSettings: Flow<PanelTheme> = dataStore.data.map { preferences ->
        PanelTheme(
            mode = preferences[THEME_MODE_KEY] ?: "dark",
            accent = preferences[THEME_ACCENT_KEY] ?: "",
            dynamicColor = preferences[THEME_DYNAMIC_COLOR_KEY] ?: false,
            heroAutoplay = preferences[THEME_HERO_AUTOPLAY_KEY] ?: true,
            heroIntervalS = preferences[THEME_HERO_INTERVAL_S_KEY] ?: 3,
            heroMax = preferences[THEME_HERO_MAX_KEY] ?: 6,
        )
    }

    /** Record one received theme block, from the same successful poll as [saveRemoteFlags]. */
    suspend fun saveTheme(theme: PanelTheme) {
        dataStore.edit { preferences ->
            preferences[THEME_MODE_KEY] = theme.mode
            preferences[THEME_ACCENT_KEY] = theme.accent
            preferences[THEME_DYNAMIC_COLOR_KEY] = theme.dynamicColor
            preferences[THEME_HERO_AUTOPLAY_KEY] = theme.heroAutoplay
            preferences[THEME_HERO_INTERVAL_S_KEY] = theme.heroIntervalS
            preferences[THEME_HERO_MAX_KEY] = theme.heroMax
        }
    }

    /**
     * The operator's disclaimer, mirrored the same way as the theme:
     * the last body actually received is what the app shows, so a dead
     * server on launch leaves the previous disclaimer in force. Empty text
     * means "nothing published" — the dialog never opens on an empty text,
     * and a retraction (the operator clearing the text) clears it here too.
     * The version is what the app compares against what it has already
     * shown; a negative version is a typo and reads as 0.
     */
    val disclaimer: Flow<PanelDisclaimer> = dataStore.data.map { preferences ->
        PanelDisclaimer(
            text = preferences[DISCLAIMER_TEXT_KEY] ?: "",
            version = (preferences[DISCLAIMER_VERSION_KEY] ?: 0).coerceAtLeast(0),
            email = preferences[DISCLAIMER_EMAIL_KEY] ?: "",
        )
    }

    /** Record one received disclaimer, from the same successful poll as [saveTheme]. */
    suspend fun saveDisclaimer(disclaimer: PanelDisclaimer) {
        dataStore.edit { preferences ->
            preferences[DISCLAIMER_TEXT_KEY] = disclaimer.text
            preferences[DISCLAIMER_VERSION_KEY] = disclaimer.version.coerceAtLeast(0)
            preferences[DISCLAIMER_EMAIL_KEY] = disclaimer.email
        }
    }

    /**
     * The disclaimer version this install has already accepted. -1 means
     * "never shown one": a published version 0 still has to be shown once,
     * because 0 is a real version the operator may have published, not the
     * absence of one.
     */
    val disclaimerSeenVersion: Flow<Int> = dataStore.data.map { preferences ->
        preferences[DISCLAIMER_SEEN_VERSION_KEY] ?: -1
    }

    /** Record that the viewer read (and accepted) this disclaimer version. */
    suspend fun acceptDisclaimer(version: Int) {
        dataStore.edit { preferences ->
            preferences[DISCLAIMER_SEEN_VERSION_KEY] = version.coerceAtLeast(0)
        }
    }

    /**
     * Whether this install shares anonymous usage totals with the operator:
     * null means "never asked" (the first-run dialog is still due), true is
     * "share totals", false is "no thanks". The choice gates everything
     * Tracking A sends — headers, the usage block, and the counters
     * themselves — and it is changeable in Settings at any time.
     */
    val analyticsConsent: Flow<Boolean?> = dataStore.data.map { preferences ->
        when (preferences[ANALYTICS_CONSENT_KEY]) {
            "accepted" -> true
            "declined" -> false
            else -> null
        }
    }

    /** Record the viewer's answer to the first-run totals dialog. */
    suspend fun saveAnalyticsConsent(accepted: Boolean) {
        dataStore.edit { preferences ->
            preferences[ANALYTICS_CONSENT_KEY] = if (accepted) "accepted" else "declined"
        }
    }

    /**
     * Frame-audit O1 (29 Nov 2026): when the viewer tapped "Skip for
     * now" on the totals dialog, in epoch millis — null when never
     * skipped. A skip is an answer too: the dialog must not return on
     * the next launch (the old in-memory flag died with the process,
     * so a warm start re-asked). The dialog re-appears at most once
     * more, and only after [ANALYTICS_SKIP_REASK_DELAY_MS] have passed
     * — never on the next launch.
     */
    val analyticsConsentSkippedAt: Flow<Long?> = dataStore.data.map { preferences ->
        preferences[ANALYTICS_CONSENT_SKIPPED_AT_KEY]
    }

    /** Record a "Skip for now" on the totals dialog, with the time. */
    suspend fun saveAnalyticsConsentSkipped(nowMs: Long = System.currentTimeMillis()) {
        dataStore.edit { preferences ->
            preferences[ANALYTICS_CONSENT_SKIPPED_AT_KEY] = nowMs
        }
    }


    /**
     * The random id this install reports as `X-Install-Id`, or null when none
     * was minted yet. Minting happens only for a viewer who said yes (see
     * [ensureInstallUuid]): an id that exists before consent would be an
     * identifier stored for a viewer who never agreed to be counted.
     */
    suspend fun installUuid(): String? = dataStore.data.map { preferences ->
        preferences[INSTALL_UUID_KEY]?.takeIf { it.isNotBlank() }
    }.first()

    /** Mint the install id if there is none yet, and return it. */
    suspend fun ensureInstallUuid(): String {
        installUuid()?.let { return it }
        val minted = newInstallUuid()
        dataStore.edit { preferences ->
            preferences[INSTALL_UUID_KEY] = minted
        }
        return installUuid() ?: minted
    }

    /**
     * The best picture a free viewer may play, as the operator set it:
     * "480p" or "720p". Anything else the server sent — a typo, an older
     * deployment — reads as the shipped "480p", the standing launch
     * default: playback always starts at 480p unless the viewer set
     * their own default.
     */
    val freeQualityCap: Flow<String> = dataStore.data.map { preferences ->
        (preferences[FREE_QUALITY_CAP_KEY] ?: "480p")
            .takeIf { it == "480p" || it == "720p" } ?: "480p"
    }

    /** Record one received free quality cap, from the same successful poll as [saveTheme]. */
    suspend fun saveFreeQualityCap(cap: String) {
        dataStore.edit { preferences ->
            preferences[FREE_QUALITY_CAP_KEY] =
                cap.takeIf { it == "480p" || it == "720p" } ?: "480p"
        }
    }

    // ── The device prober's remote config + the viewer's own switch ─────────
    //
    // Mirrored from the `probe` block of the same successful remote-config
    // body as the switches above: the last body actually received is what
    // the prober obeys, so a dead server on launch leaves the previous
    // config in force. Every field defaults to the shipped behaviour
    // (on, daily, 10 per batch, 100 per day). The watcher writes only
    // when the body actually carried a `probe` block — an older
    // deployment must never overwrite the operator's live values with
    // shipped defaults. The viewer's switch is separate and defaults ON:
    // turning it off stops assignments and reports, and changes nothing
    // else about the app.

    /** The operator's prober config, as last received (or the shipped defaults). */
    override val probeConfig: Flow<ProbeConfig> = dataStore.data.map { preferences ->
        ProbeConfig(
            enabled = preferences[PROBE_ENABLED_KEY] ?: true,
            frequency = ProbeFrequency.entries.firstOrNull {
                it.wire == preferences[PROBE_FREQUENCY_KEY]
            } ?: ProbeFrequency.DAILY,
            batchSize = preferences[PROBE_BATCH_SIZE_KEY] ?: ProbeConfig.DEFAULT_BATCH_SIZE,
            dailyCap = preferences[PROBE_DAILY_CAP_KEY] ?: ProbeConfig.DEFAULT_DAILY_CAP,
            assignPolicy = preferences[PROBE_ASSIGN_POLICY_KEY]
                ?: ProbeConfig.DEFAULT_ASSIGN_POLICY,
            assignTarget = preferences[PROBE_ASSIGN_TARGET_KEY] ?: "",
            minRecheckIntervalSeconds = preferences[PROBE_MIN_RECHECK_KEY]
                ?: ProbeConfig.DEFAULT_MIN_RECHECK_INTERVAL_S,
        )
    }

    /** Record one received prober block, from the same successful poll as [saveRemoteFlags]. */
    suspend fun saveProbeConfig(config: ProbeConfig) {
        dataStore.edit { preferences ->
            preferences[PROBE_ENABLED_KEY] = config.enabled
            preferences[PROBE_FREQUENCY_KEY] = config.frequency.wire
            preferences[PROBE_BATCH_SIZE_KEY] = config.batchSize
            preferences[PROBE_DAILY_CAP_KEY] = config.dailyCap
            preferences[PROBE_ASSIGN_POLICY_KEY] = config.assignPolicy
            preferences[PROBE_ASSIGN_TARGET_KEY] = config.assignTarget
            preferences[PROBE_MIN_RECHECK_KEY] = config.minRecheckIntervalSeconds
        }
    }

    /** The viewer's own "Help keep links working" switch; ON unless they turned it off. */
    override val probeUserEnabled: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[PROBE_USER_ENABLED_KEY] ?: true
    }

    suspend fun saveProbeUserEnabled(enabled: Boolean) {
        dataStore.edit { preferences -> preferences[PROBE_USER_ENABLED_KEY] = enabled }
    }

    /**
     * The last entitlement the ledger confirmed, mirrored here so a restart does not have to
     * wait for a round trip before it knows what this account may play. It is a CACHE of the
     * server's answer, never a second authority: a signed-out device clears it, and every
     * successful `GET /api/v2/account/entitlement` overwrites it.
     */
    val storedEntitlement: Flow<AccountEntitlement?> = dataStore.data.map { preferences ->
        val vip = preferences[VIP_ACTIVE_KEY] ?: return@map null
        AccountEntitlement(
            vip = vip,
            vipUntil = preferences[VIP_UNTIL_KEY] ?: 0.0,
            pending = preferences[VIP_PENDING_CLAIM_KEY] ?: false,
            vipCancelledAt = preferences[VIP_CANCELLED_AT_KEY],
        )
    }

    suspend fun saveEntitlement(entitlement: AccountEntitlement) {
        dataStore.edit { preferences ->
            preferences[VIP_ACTIVE_KEY] = entitlement.vip
            preferences[VIP_UNTIL_KEY] = entitlement.vipUntil
            preferences[VIP_PENDING_CLAIM_KEY] = entitlement.pending
            val cancelledAt = entitlement.vipCancelledAt
            if (cancelledAt != null && cancelledAt > 0.0) {
                preferences[VIP_CANCELLED_AT_KEY] = cancelledAt
            } else {
                preferences.remove(VIP_CANCELLED_AT_KEY)
            }
        }
    }

    suspend fun clearStoredEntitlement() {
        dataStore.edit { preferences ->
            preferences.remove(VIP_ACTIVE_KEY)
            preferences.remove(VIP_UNTIL_KEY)
            preferences.remove(VIP_PENDING_CLAIM_KEY)
            preferences.remove(VIP_CANCELLED_AT_KEY)
        }
    }

    val vipPendingCancel: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[VIP_PENDING_CANCEL_KEY] ?: false
    }

    val vipPendingCancelReason: Flow<String?> = dataStore.data.map { preferences ->
        preferences[VIP_PENDING_CANCEL_REASON_KEY]
    }

    suspend fun setVipPendingCancel(pending: Boolean, reason: String? = null) {
        dataStore.edit { preferences ->
            if (pending) {
                preferences[VIP_PENDING_CANCEL_KEY] = true
                if (reason != null && reason.isNotBlank()) {
                    preferences[VIP_PENDING_CANCEL_REASON_KEY] = reason
                } else {
                    preferences.remove(VIP_PENDING_CANCEL_REASON_KEY)
                }
            } else {
                preferences.remove(VIP_PENDING_CANCEL_KEY)
                preferences.remove(VIP_PENDING_CANCEL_REASON_KEY)
            }
        }
    }

    // ── The playback & display preferences ──────────────────────────────────────
    //
    // All five are stored here rather than left in a ViewModel because a preference the
    // app forgets on process death is a control that lies: the chip row shows the tap for
    // the rest of the session and then silently reverts. Each default is the value the
    // consumer would have chosen anyway, so an install that never opens this screen
    // behaves exactly as it did before these keys existed.

    /** [com.raddstream.app.viewmodel.ImageQuality] enum name; `AUTO` unless told otherwise. */
    val imageQualityChoice: Flow<String> = dataStore.data.map { preferences ->
        preferences[IMAGE_QUALITY_KEY] ?: DEFAULT_IMAGE_QUALITY
    }

    suspend fun saveImageQualityChoice(name: String) {
        dataStore.edit { preferences -> preferences[IMAGE_QUALITY_KEY] = name }
    }

    /** May images and kept items be fetched while on metered mobile data? */
    val mobileDataAllowed: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[MOBILE_DATA_KEY] ?: false
    }

    suspend fun saveMobileDataAllowed(enabled: Boolean) {
        dataStore.edit { preferences -> preferences[MOBILE_DATA_KEY] = enabled }
    }

    /**
     * Data Saver: on mobile data, titles start at 480p and the server is
     * asked for its data-saving copy. On by default — mobile data is the
     * expensive network for most viewers here, and the switch is one tap
     * away in Settings for anyone who wants full quality on the go.
     */
    val dataSaver: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[DATA_SAVER_KEY] ?: true
    }

    suspend fun saveDataSaver(enabled: Boolean) {
        dataStore.edit { preferences -> preferences[DATA_SAVER_KEY] = enabled }
    }

    /**
     * Downloads only on Wi-Fi. On by default — a kept title is hundreds of
     * megabytes, and starting one on mobile data by accident is the expensive
     * mistake this exists to prevent. The viewer can switch it off in
     * Settings; the download then starts on whatever network is up.
     */
    val wifiOnlyDownloads: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[WIFI_ONLY_DOWNLOADS_KEY] ?: true
    }

    suspend fun saveWifiOnlyDownloads(enabled: Boolean) {
        dataStore.edit { preferences -> preferences[WIFI_ONLY_DOWNLOADS_KEY] = enabled }
    }

    /**
     * Data Saver mode — the all-time data totals (Dec 2026). The session
     * counters live in [DataUsageTracker]; these are the persisted totals
     * the Settings "Data used" row reads. Flushed in 1 MB steps by the
     * tracker, so a hot path never writes per segment.
     */
    val dataUsageStreamedBytes: Flow<Long> = dataStore.data.map { preferences ->
        preferences[DATA_USAGE_STREAMED_BYTES_KEY] ?: 0L
    }

    val dataUsageDownloadedBytes: Flow<Long> = dataStore.data.map { preferences ->
        preferences[DATA_USAGE_DOWNLOADED_BYTES_KEY] ?: 0L
    }

    /** Add freshly counted bytes to the all-time totals, in one edit. */
    suspend fun addDataUsage(streamedBytes: Long, downloadedBytes: Long) {
        if (streamedBytes <= 0L && downloadedBytes <= 0L) return
        dataStore.edit { preferences ->
            if (streamedBytes > 0L) {
                preferences[DATA_USAGE_STREAMED_BYTES_KEY] =
                    (preferences[DATA_USAGE_STREAMED_BYTES_KEY] ?: 0L) + streamedBytes
            }
            if (downloadedBytes > 0L) {
                preferences[DATA_USAGE_DOWNLOADED_BYTES_KEY] =
                    (preferences[DATA_USAGE_DOWNLOADED_BYTES_KEY] ?: 0L) + downloadedBytes
            }
        }
    }

    /**
     * Data Saver mode — downloads deferred to Wi-Fi (Dec 2026). A download
     * the viewer asked for on mobile data while Wi-Fi-only is on is not
     * refused; it waits here until Wi-Fi arrives (or the viewer taps
     * "Download now"). The ids are the download rows' ids.
     */
    val deferredDownloads: Flow<Set<String>> = dataStore.data.map { preferences ->
        preferences[DEFERRED_DOWNLOADS_KEY] ?: emptySet()
    }

    suspend fun deferDownload(id: String) {
        dataStore.edit { preferences ->
            val current = preferences[DEFERRED_DOWNLOADS_KEY] ?: emptySet()
            preferences[DEFERRED_DOWNLOADS_KEY] = current + id
        }
    }

    suspend fun clearDownloadDeferral(id: String) {
        dataStore.edit { preferences ->
            val current = preferences[DEFERRED_DOWNLOADS_KEY] ?: emptySet()
            preferences[DEFERRED_DOWNLOADS_KEY] = current - id
        }
    }

    /**
     * Delete a finished movie's download on its own, to free the space. Off
     * by default (user decision 04:42 PKT 20 Nov — auto-deleting files a
     * viewer downloaded is the kind of surprise that loses trust); the
     * viewer can switch it on in Settings, and a series keep is never
     * touched — one watched episode does not mean the season file is done.
     * The notice names what was deleted.
     */
    val autoDeleteWatched: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[AUTO_DELETE_WATCHED_KEY] ?: false
    }

    suspend fun saveAutoDeleteWatched(enabled: Boolean) {
        dataStore.edit { preferences -> preferences[AUTO_DELETE_WATCHED_KEY] = enabled }
    }

    /**
     * Smart Downloads (plan E2): when ON, the next unwatched episode of
     * each series the viewer follows downloads itself on Wi-Fi, so it is
     * ready offline. OFF by default — an automatic download is a choice
     * the viewer has to make, not one the app makes for them. The pass
     * is always Wi-Fi-only and stops below the 500 MB free-space floor,
     * independent of [wifiOnlyDownloads].
     */
    val smartDownloadsEnabled: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[SMART_DOWNLOADS_KEY] ?: false
    }

    suspend fun saveSmartDownloadsEnabled(enabled: Boolean) {
        dataStore.edit { preferences -> preferences[SMART_DOWNLOADS_KEY] = enabled }
    }

    /**
     * REA #5 (Netflix, Nov 2026): how much space Downloads For You may
     * use, in whole gigabytes — the user-chosen budget ("Choose how many
     * GB of movies and shows you want downloaded for you"). 2 GB by
     * default: enough for a few episodes, small enough that an automatic
     * download never eats the phone. The runner counts only episodes
     * still on the device, and an episode whose size the server never
     * stated counts as zero — never as a guess.
     */
    val downloadsForYouCapGb: Flow<Int> = dataStore.data.map { preferences ->
        preferences[DOWNLOADS_FOR_YOU_CAP_GB_KEY] ?: DOWNLOADS_FOR_YOU_CAP_DEFAULT_GB
    }

    suspend fun saveDownloadsForYouCapGb(gb: Int) {
        dataStore.edit { preferences -> preferences[DOWNLOADS_FOR_YOU_CAP_GB_KEY] = gb }
    }

    /**
     * P2-5 (B-23): enter picture-in-picture automatically when the viewer
     * leaves the player while a VOD title is playing. ON by default — the
     * 2027 default for a video app — and the viewer can turn it off in
     * Settings → Player. The system setting still wins at entry time (see
     * isPipAllowedBySystem): if PiP is off for this app in the system
     * settings, the auto-enter silently skips. Live never auto-enters.
     */
    val autoPip: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[AUTO_PIP_KEY] ?: true
    }

    suspend fun saveAutoPip(enabled: Boolean) {
        dataStore.edit { preferences -> preferences[AUTO_PIP_KEY] = enabled }
    }

    /** How long an offline keep survives before the sweeper deletes it: 3 or 6 hours. */
    val keepTtlHours: Flow<Int> = dataStore.data.map { preferences ->
        preferences[KEEP_TTL_KEY]?.takeIf { it == KEEP_TTL_HOURS_3 || it == KEEP_TTL_HOURS_6 }
            ?: DEFAULT_KEEP_TTL_HOURS
    }

    suspend fun saveKeepTtlHours(hours: Int) {
        val safe = if (hours == KEEP_TTL_HOURS_6) KEEP_TTL_HOURS_6 else KEEP_TTL_HOURS_3
        dataStore.edit { preferences -> preferences[KEEP_TTL_KEY] = safe }
    }

    /**
     * Preferred subtitle language as the user named it; null means "never set" (the region's
     * default applies — see [com.raddstream.app.player.LanguageDefaults]), and the literal
     * [SUBTITLE_OFF] means off. Off used to be stored as a removal, which made it
     * indistinguishable from never-set; an explicit Off stored as nothing would come back as
     * the region's English on the next playback.
     */
    val preferredSubtitleLanguage: Flow<String?> = dataStore.data.map { preferences ->
        preferences[PREFERRED_SUBTITLE_LANGUAGE_KEY]
    }

    suspend fun savePreferredSubtitleLanguage(language: String?) {
        val clean = language?.trim()?.takeIf { it.isNotEmpty() }
        dataStore.edit { preferences ->
            if (clean == null) preferences.remove(PREFERRED_SUBTITLE_LANGUAGE_KEY)
            else preferences[PREFERRED_SUBTITLE_LANGUAGE_KEY] = clean
        }
    }

    /**
     * How subtitles look: size, vertical seat, weight, plate, colour, font, edge, and whether
     * an embedded track keeps its own styles — one snapshot of eight keys. Read as one value
     * so a style cannot land on the player half-applied, and so the sheet's controls and the
     * two render paths always agree on what the viewer asked for.
     *
     * [com.raddstream.app.player.SubtitleUiSettings.delayMs] is deliberately NOT stored HERE.
     * The sync sheet promises to hold the offset per title, and a delay is a correction to
     * one file's muxing, not a taste: carrying yesterday's +4.2s onto the next title would
     * make subtitles wrong on a file that never needed it — so it lives per work in
     * [com.raddstream.app.data.local.TitleSyncPrefs] instead, keyed by workRef, and the
     * player re-applies its live offset through `withDelay` whenever this flow answers.
     */
    val subtitleStyle: Flow<SubtitleUiSettings> = dataStore.data.map { preferences ->
        subtitleStyleOf(
            sizePercent = preferences[SUBTITLE_SIZE_KEY],
            bottomFraction = preferences[SUBTITLE_BOTTOM_FRACTION_KEY],
            bold = preferences[SUBTITLE_BOLD_KEY],
            textBackground = preferences[SUBTITLE_BACKGROUND_KEY],
            colour = preferences[SUBTITLE_COLOUR_KEY],
            font = preferences[SUBTITLE_FONT_KEY],
            edge = preferences[SUBTITLE_EDGE_KEY],
            useEmbeddedStyles = preferences[SUBTITLE_EMBEDDED_STYLES_KEY],
        )
    }

    /** Remember the look. Clamped on the way in, so the store never holds an unusable style. */
    suspend fun saveSubtitleStyle(style: SubtitleUiSettings) {
        val safe = style.clamped()
        dataStore.edit { preferences ->
            preferences[SUBTITLE_SIZE_KEY] = safe.sizePercent
            preferences[SUBTITLE_BOTTOM_FRACTION_KEY] = safe.bottomFraction
            preferences[SUBTITLE_BOLD_KEY] = safe.bold
            preferences[SUBTITLE_BACKGROUND_KEY] = safe.textBackground
            preferences[SUBTITLE_COLOUR_KEY] = safe.colour.wireName
            preferences[SUBTITLE_FONT_KEY] = safe.font.wireName
            preferences[SUBTITLE_EDGE_KEY] = safe.edge.wireName
            preferences[SUBTITLE_EMBEDDED_STYLES_KEY] = safe.useEmbeddedStyles
        }
    }

    /** Dynamic colour from the wallpaper: OFF, because the brand scheme is the design. */
    val dynamicColorEnabled: Flow<Boolean> = dataStore.data.map { preferences ->
        preferences[DYNAMIC_COLOR_KEY] ?: false
    }

    suspend fun saveDynamicColorEnabled(enabled: Boolean) {
        dataStore.edit { preferences -> preferences[DYNAMIC_COLOR_KEY] = enabled }
    }

    /**
     * The player's chrome mode: [com.raddstream.app.player.ViewMode] enum name, `STANDARD`
     * unless the viewer opted into Ghost. Persisted for the same reason as the other rows
     * above — a viewer who watches in a chrome-less frame every night should not have to
     * re-enter it for every episode, and a player that forgets it is a control that lies.
     * An unreadable stored name is [DEFAULT_VIEW_MODE], never a guess.
     */
    val viewModeChoice: Flow<String> = dataStore.data.map { preferences ->
        preferences[VIEW_MODE_KEY]?.takeIf { it == VIEW_MODE_STANDARD || it == VIEW_MODE_PURE_CINEMA }
            ?: DEFAULT_VIEW_MODE
    }

    suspend fun saveViewModeChoice(name: String) {
        val safe = if (name == VIEW_MODE_PURE_CINEMA) VIEW_MODE_PURE_CINEMA else VIEW_MODE_STANDARD
        dataStore.edit { preferences -> preferences[VIEW_MODE_KEY] = safe }
    }

    /**
     * MX idea #3: the decoder mode the viewer chose — [com.raddstream.app.player.DecoderMode]
     * enum name, `HARDWARE` unless they tapped the top-bar chip to software. Persisted for
     * the same reason as the chrome mode above — a viewer who watches in software every
     * night should not have to re-tap it for every episode, and a player that forgets it
     * is a control that lies. An unreadable stored name is [DEFAULT_DECODER_MODE], never a
     * guess. The automatic failover never writes here: a fallback is ephemeral, and the
     * next title starts in the mode the viewer chose.
     */
    val decoderMode: Flow<String> = dataStore.data.map { preferences ->
        preferences[DECODER_MODE_KEY]?.takeIf { it == DECODER_MODE_HARDWARE || it == DECODER_MODE_SOFTWARE }
            ?: DEFAULT_DECODER_MODE
    }

    suspend fun saveDecoderMode(name: String) {
        val safe = if (name == DECODER_MODE_SOFTWARE) DECODER_MODE_SOFTWARE else DECODER_MODE_HARDWARE
        dataStore.edit { preferences -> preferences[DECODER_MODE_KEY] = safe }
    }

    // ── MX idea #7: Kids Lock ─────────────────────────────────────────────
    //
    // The parent's 4-digit PIN, stored only as a salted SHA-256 hash —
    // never plaintext, never in a log. The salt is a random UUID minted
    // at setup and stored beside the hash, so two installs with the same
    // PIN store different hashes. There is no recovery without clearing
    // app data: this app has no account to prove ownership to, and a
    // reset question a child can answer is not a lock. The setup screen
    // says so out loud. See [com.raddstream.app.viewmodel.KidsLock].

    /** The salted hash of the parent PIN, or null when no PIN is set. */
    val kidsLockPinHash: Flow<String?> = dataStore.data.map { preferences ->
        preferences[KIDS_LOCK_PIN_HASH_KEY]?.takeIf { it.isNotBlank() }
    }

    /** The salt the hash above was minted with, or null when no PIN is set. */
    val kidsLockSalt: Flow<String?> = dataStore.data.map { preferences ->
        preferences[KIDS_LOCK_SALT_KEY]?.takeIf { it.isNotBlank() }
    }

    /** True once a PIN exists — the setup flow's "already set up" answer. */
    val kidsLockPinSet: Flow<Boolean> = dataStore.data.map { preferences ->
        !preferences[KIDS_LOCK_PIN_HASH_KEY].isNullOrBlank() &&
            !preferences[KIDS_LOCK_SALT_KEY].isNullOrBlank()
    }

    /**
     * Whether Kids Mode is on right now. False until the parent turns it
     * on — a build that never sets a PIN behaves exactly as before.
     * The mode survives a restart by design (a lock that drops on reboot
     * is a suggestion), and only the PIN turns it off.
     */
    // Revyl 3413: distinct — DataStore re-emits the whole preferences
    // map on EVERY edit, and RemoteConfigWatcher writes flags/theme/
    // disclaimer/cap on each 5-minute poll (plus once at startup), so
    // without this the flag "changed" to the same value several times
    // per poll. Every collector paid for it: Browse/Search rebuild
    // their Pager from page 1 on each emission (the "Most available"
    // grid visibly reloaded, skeletons and a new order, mid-scroll),
    // and Home/Detail/Player re-ran their kids-mode reactions. Only a
    // real flip may emit now.
    val kidsModeActive: Flow<Boolean> =
        dataStore.data.distinctBoolean(KIDS_MODE_ACTIVE_KEY, default = false)

    /** Set a new PIN (minting a fresh salt), replacing any PIN before it. */
    suspend fun saveKidsLockPin(pin: String) {
        val salt = java.util.UUID.randomUUID().toString()
        val hash = com.raddstream.app.viewmodel.KidsLock.hashPin(pin, salt)
        dataStore.edit { preferences ->
            preferences[KIDS_LOCK_SALT_KEY] = salt
            preferences[KIDS_LOCK_PIN_HASH_KEY] = hash
        }
    }

    /** Forget the PIN entirely. Kids Mode, if on, goes off with it. */
    suspend fun clearKidsLockPin() {
        dataStore.edit { preferences ->
            preferences.remove(KIDS_LOCK_SALT_KEY)
            preferences.remove(KIDS_LOCK_PIN_HASH_KEY)
            preferences.remove(KIDS_MODE_ACTIVE_KEY)
        }
    }

    /** Whether [pin] is the PIN on file. False when no PIN was ever set. */
    suspend fun verifyKidsPin(pin: String): Boolean {
        val salt = kidsLockSalt.first()
        val hash = kidsLockPinHash.first()
        return com.raddstream.app.viewmodel.KidsLock.verifyPin(pin, salt, hash)
    }

    /** Turn Kids Mode on or off. The caller proves the PIN first. */
    suspend fun setKidsModeActive(active: Boolean) {
        dataStore.edit { preferences ->
            preferences[KIDS_MODE_ACTIVE_KEY] = active
        }
    }

    /**
     * The VIP payment reference the viewer entered, or null when nothing is awaiting
     * verification. This deployment has no endpoint that receives a transaction id, so
     * the reference is kept HERE — on the device that typed it — and the screen says
     * exactly that. Storing it is not activation: nothing in this app treats a pending
     * reference as a paid account.
     */
    val vipPendingSubmission: Flow<VipPendingSubmission?> = dataStore.data.map { preferences ->
        val transactionId = preferences[VIP_PENDING_TID_KEY]?.takeIf { it.isNotBlank() }
            ?: return@map null
        VipPendingSubmission(
            transactionId = transactionId,
            plan = preferences[VIP_PENDING_PLAN_KEY].orEmpty(),
            method = preferences[VIP_PENDING_METHOD_KEY].orEmpty(),
            amountPkr = preferences[VIP_PENDING_AMOUNT_KEY] ?: 0,
            submittedAt = preferences[VIP_PENDING_SUBMITTED_AT_KEY] ?: 0L,
        )
    }

    suspend fun saveVipPendingSubmission(submission: VipPendingSubmission) {
        val tid = submission.transactionId.trim()
        if (tid.isEmpty()) return
        dataStore.edit { preferences ->
            preferences[VIP_PENDING_TID_KEY] = tid
            preferences[VIP_PENDING_PLAN_KEY] = submission.plan
            preferences[VIP_PENDING_METHOD_KEY] = submission.method
            preferences[VIP_PENDING_AMOUNT_KEY] = submission.amountPkr
            preferences[VIP_PENDING_SUBMITTED_AT_KEY] = submission.submittedAt
        }
    }

    suspend fun clearVipPendingSubmission() {
        dataStore.edit { preferences ->
            preferences.remove(VIP_PENDING_TID_KEY)
            preferences.remove(VIP_PENDING_PLAN_KEY)
            preferences.remove(VIP_PENDING_METHOD_KEY)
            preferences.remove(VIP_PENDING_AMOUNT_KEY)
            preferences.remove(VIP_PENDING_SUBMITTED_AT_KEY)
        }
    }

    /**
     * When the current rewarded-ad VIP pass lapses, in epoch milliseconds; `0` means
     * no pass has ever been granted. Stored here rather than in a ViewModel because a
     * reward the app forgets on process death would be a reward the viewer did not get.
     */
    val rewardedVipExpiresAt: Flow<Long> = dataStore.data.map { preferences ->
        preferences[REWARDED_VIP_EXPIRES_AT_KEY] ?: 0L
    }

    /**
     * Grant [hours] of VIP for watching a rewarded ad.
     *
     * A second grant while a pass is still live extends it from its current expiry
     * instead of truncating the remaining time. The value is a wall-clock instant so
     * it survives a reboot; it is private app state, not a server entitlement, and the
     * screen says so rather than implying a paid membership.
     */
    suspend fun grantRewardedVip(hours: Int = DEFAULT_REWARDED_VIP_HOURS) {
        val safeHours = hours.coerceIn(1, MAX_REWARDED_VIP_HOURS)
        val addedMs = safeHours * 60L * 60_000L
        dataStore.edit { preferences ->
            val now = System.currentTimeMillis()
            val current = preferences[REWARDED_VIP_EXPIRES_AT_KEY] ?: 0L
            preferences[REWARDED_VIP_EXPIRES_AT_KEY] = maxOf(now, current) + addedMs
        }
    }

    /** Whether a rewarded-ad pass is live right now. Suspends while DataStore loads. */
    suspend fun isRewardedVipActive(): Boolean =
        rewardedVipExpiresAt.first() > System.currentTimeMillis()

    companion object {
        private val SERVER_URL_KEY = stringPreferencesKey("server_url")
        private val AUDIO_BOOST_LEVEL_KEY = floatPreferencesKey("audio_boost_level")
        private val EQ_STATE_KEY = stringPreferencesKey("player_eq_state")
        private val PREFERRED_AUDIO_LANGUAGE_KEY = stringPreferencesKey("preferred_audio_language")
        private val USER_REGION_KEY = stringPreferencesKey("user_region")
        private val REGION_RECORDED_KEY = booleanPreferencesKey("region_choice_recorded")
        private val LAN_SHARE_ENABLED_KEY = booleanPreferencesKey("lan_share_enabled")
        private val MAINTENANCE_MODE_KEY = booleanPreferencesKey("maintenance_mode")
        private val FEATURE_DOWNLOADS_KEY = booleanPreferencesKey("feature_downloads")
        private val FEATURE_SHARING_KEY = booleanPreferencesKey("feature_sharing")
        private val FEATURE_SEARCH_KEY = booleanPreferencesKey("feature_search")
        private val FEATURE_PURE_CINEMA_KEY = booleanPreferencesKey("feature_pure_cinema")
        // MX #9 — the server's chromecast switch, mirrored by RemoteConfigWatcher.
        private val FEATURE_CAST_KEY = booleanPreferencesKey("feature_cast")
        private val FEATURE_QUALITY_GATE_KEY = booleanPreferencesKey("feature_quality_gate")
        private val FEATURE_ADS_KEY = booleanPreferencesKey("feature_ads")
        private val PROBE_ENABLED_KEY = booleanPreferencesKey("probe_enabled")
        private val PROBE_FREQUENCY_KEY = stringPreferencesKey("probe_frequency")
        private val PROBE_BATCH_SIZE_KEY = intPreferencesKey("probe_batch_size")
        private val PROBE_DAILY_CAP_KEY = intPreferencesKey("probe_daily_cap")
        private val PROBE_ASSIGN_POLICY_KEY = stringPreferencesKey("probe_assign_policy")
        private val PROBE_ASSIGN_TARGET_KEY = stringPreferencesKey("probe_assign_target")
        private val PROBE_MIN_RECHECK_KEY = intPreferencesKey("probe_min_recheck_interval")
        private val PROBE_USER_ENABLED_KEY = booleanPreferencesKey("probe_user_enabled")
        private val THEME_MODE_KEY = stringPreferencesKey("theme_mode")
        private val DISCLAIMER_TEXT_KEY = stringPreferencesKey("disclaimer_text")
        private val DISCLAIMER_VERSION_KEY = intPreferencesKey("disclaimer_version")
        private val DISCLAIMER_EMAIL_KEY = stringPreferencesKey("disclaimer_email")
        // 1-22: these three are internal (not private) so
        // ServerSettingsCorruptionTest can reference the exact keys instead
        // of duplicating their names — a renamed key must fail the test
        // at compile time, not silently test the old name.
        internal val DISCLAIMER_SEEN_VERSION_KEY = intPreferencesKey("disclaimer_seen_version")
        internal val ANALYTICS_CONSENT_KEY = stringPreferencesKey("analytics_consent")

        /**
         * Frame-audit O1: the gap before a skipped totals dialog may ask
         * again — three days, so a "Skip for now" never returns on the
         * next launch, warm start, or same-day revisit.
         */
        const val ANALYTICS_SKIP_REASK_DELAY_MS = 3L * 24 * 60 * 60 * 1000
        internal val ANALYTICS_CONSENT_SKIPPED_AT_KEY = longPreferencesKey("analytics_consent_skipped_at")
        private val INSTALL_UUID_KEY = stringPreferencesKey("install_uuid")
        private val FREE_QUALITY_CAP_KEY = stringPreferencesKey("free_quality_cap")
        private val THEME_ACCENT_KEY = stringPreferencesKey("theme_accent")
        private val THEME_DYNAMIC_COLOR_KEY = booleanPreferencesKey("theme_dynamic_color")
        private val THEME_HERO_AUTOPLAY_KEY = booleanPreferencesKey("theme_hero_autoplay")
        private val THEME_HERO_INTERVAL_S_KEY = intPreferencesKey("theme_hero_interval_s")
        private val THEME_HERO_MAX_KEY = intPreferencesKey("theme_hero_max")
        private val VIP_ACTIVE_KEY = booleanPreferencesKey("vip_active")
        private val VIP_UNTIL_KEY = doublePreferencesKey("vip_until")
        private val VIP_PENDING_CLAIM_KEY = booleanPreferencesKey("vip_pending_claim")
        private val VIP_CANCELLED_AT_KEY = doublePreferencesKey("vip_cancelled_at")
        private val VIP_PENDING_CANCEL_KEY = booleanPreferencesKey("vip_pending_cancel")
        private val VIP_PENDING_CANCEL_REASON_KEY = stringPreferencesKey("vip_pending_cancel_reason")
        private val SYNC_KEY_KEY = stringPreferencesKey("sync_key")
        private val TRIAL_SECONDS_REMAINING_KEY = doublePreferencesKey("trial_seconds_remaining")
        private val TRIAL_RECORDED_AT_MS_KEY = longPreferencesKey("trial_recorded_at_ms")
        private val TRIAL_KEY_UNSEEN_KEY = booleanPreferencesKey("trial_key_unseen")
        private val TRIAL_NOTE_DISMISSED_KEY = booleanPreferencesKey("trial_note_dismissed")
        private val HOME_CACHE_JSON_KEY = stringPreferencesKey("home_cache_json")
        private val PICK_THREE_DONE_KEY = booleanPreferencesKey("pick_three_done")
        private val PICK_THREE_SHOWN_KEY = booleanPreferencesKey("pick_three_shown")
        private val ONBOARDING_SEEN_KEY = booleanPreferencesKey("onboarding_seen")
        private val FIRST_BROWSE_DONE_KEY = booleanPreferencesKey("first_browse_done")
        private val AUTOPLAY_NEXT_KEY = booleanPreferencesKey("player_autoplay_next")
        private val AUTO_PIP_KEY = booleanPreferencesKey("player_auto_pip")
        private val AUTOPLAY_PREVIEWS_KEY = booleanPreferencesKey("player_autoplay_previews")
        private val DEFAULT_QUALITY_KEY = stringPreferencesKey("player_default_quality")
        private val ACCOUNT_LABEL_KEY = stringPreferencesKey("account_label")
        private val SEARCH_RECENTS_KEY = stringPreferencesKey("search_recents")
        private val SAVED_SEARCH_FILTERS_KEY = stringPreferencesKey("saved_search_filters")
        private val IMAGE_QUALITY_KEY = stringPreferencesKey("image_quality")
        private val MOBILE_DATA_KEY = booleanPreferencesKey("mobile_data_allowed")
        private val DATA_SAVER_KEY = booleanPreferencesKey("data_saver")
        private val WIFI_ONLY_DOWNLOADS_KEY = booleanPreferencesKey("wifi_only_downloads")
        private val DATA_USAGE_STREAMED_BYTES_KEY = longPreferencesKey("data_usage_streamed_bytes")
        private val DATA_USAGE_DOWNLOADED_BYTES_KEY = longPreferencesKey("data_usage_downloaded_bytes")
        private val DEFERRED_DOWNLOADS_KEY = stringSetPreferencesKey("deferred_downloads")
        private val AUTO_DELETE_WATCHED_KEY = booleanPreferencesKey("auto_delete_watched")
        private val SMART_DOWNLOADS_KEY = booleanPreferencesKey("smart_downloads")
        /** REA #5: the Downloads For You budget in whole gigabytes (default 2). */
        private val DOWNLOADS_FOR_YOU_CAP_GB_KEY = intPreferencesKey("downloads_for_you_cap_gb")
        /** REA #5: the default budget, and the middle of the 1 / 2 / 5 GB options. */
        const val DOWNLOADS_FOR_YOU_CAP_DEFAULT_GB = 2
        private val KEEP_TTL_KEY = intPreferencesKey("keep_ttl_hours")
        private val PREFERRED_SUBTITLE_LANGUAGE_KEY = stringPreferencesKey("preferred_subtitle_language")
        private val SUBTITLE_SIZE_KEY = intPreferencesKey("subtitle_size_percent")
        private val SUBTITLE_BOTTOM_FRACTION_KEY = floatPreferencesKey("subtitle_bottom_fraction")
        private val SUBTITLE_BOLD_KEY = booleanPreferencesKey("subtitle_bold")
        private val SUBTITLE_BACKGROUND_KEY = booleanPreferencesKey("subtitle_text_background")
        private val SUBTITLE_COLOUR_KEY = stringPreferencesKey("subtitle_colour")
        private val SUBTITLE_FONT_KEY = stringPreferencesKey("subtitle_font")
        private val SUBTITLE_EDGE_KEY = stringPreferencesKey("subtitle_edge")
        private val SUBTITLE_EMBEDDED_STYLES_KEY = booleanPreferencesKey("subtitle_embedded_styles")
        private val DYNAMIC_COLOR_KEY = booleanPreferencesKey("dynamic_color")
        private val VIEW_MODE_KEY = stringPreferencesKey("view_mode")
        private val DECODER_MODE_KEY = stringPreferencesKey("player_decoder_mode")
        private val KIDS_LOCK_PIN_HASH_KEY = stringPreferencesKey("kids_lock_pin_hash")
        private val KIDS_LOCK_SALT_KEY = stringPreferencesKey("kids_lock_salt")
        private val KIDS_MODE_ACTIVE_KEY = booleanPreferencesKey("kids_mode_active")
        private val VIP_PENDING_TID_KEY = stringPreferencesKey("vip_pending_tid")
        private val VIP_PENDING_PLAN_KEY = stringPreferencesKey("vip_pending_plan")
        private val VIP_PENDING_METHOD_KEY = stringPreferencesKey("vip_pending_method")
        private val VIP_PENDING_AMOUNT_KEY = intPreferencesKey("vip_pending_amount")
        private val VIP_PENDING_SUBMITTED_AT_KEY = longPreferencesKey("vip_pending_submitted_at")
        private val REWARDED_VIP_EXPIRES_AT_KEY = longPreferencesKey("rewarded_vip_expires_at")

        /** AudioBoost's own anchor and ceiling, restated here as the storage contract. */
        const val DEFAULT_AUDIO_BOOST = 1f
        const val MAX_AUDIO_BOOST = 2f

        /** The storage contract for the rows above; the UI types map onto these. */
        const val DEFAULT_IMAGE_QUALITY = "AUTO"
        const val KEEP_TTL_HOURS_3 = 3
        const val KEEP_TTL_HOURS_6 = 6
        const val DEFAULT_KEEP_TTL_HOURS = KEEP_TTL_HOURS_3
        const val SUBTITLE_OFF = "Off"

        /** The rewarded pass the screen offers: four hours, and no single grant over a day. */
        const val DEFAULT_REWARDED_VIP_HOURS = 4
        const val MAX_REWARDED_VIP_HOURS = 24

        /** [com.raddstream.app.player.ViewMode] enum names — the storage contract for the row above. */
        const val VIEW_MODE_STANDARD = "STANDARD"
        const val VIEW_MODE_PURE_CINEMA = "PURE_CINEMA"
        const val DEFAULT_VIEW_MODE = VIEW_MODE_STANDARD

        /** [com.raddstream.app.player.DecoderMode] enum names — the storage contract for the row above. */
        const val DECODER_MODE_HARDWARE = "HARDWARE"
        const val DECODER_MODE_SOFTWARE = "SOFTWARE"
        const val DEFAULT_DECODER_MODE = DECODER_MODE_HARDWARE
    }
}

/**
 * One transaction reference awaiting the operator's confirmation, as it is stored on the
 * device. [plan] is the storage name of the chosen VIP plan and [amountPkr] is what the
 * screen quoted when the reference was entered — kept together so a later price change
 * cannot silently restate what the viewer says they paid. [method] is what makes the draft
 * resubmittable: each payment method has its own reference shape on the server, so a draft
 * that forgot which one it was filed under could only ever be refused.
 */
data class VipPendingSubmission(
    val transactionId: String,
    val plan: String,
    val method: String,
    val amountPkr: Int,
    val submittedAt: Long,
)

/** How many searches the rail remembers; also the cap enforced on every write. */
internal const val SEARCH_RECENTS_MAX = 20

/**
 * The field separator for the stored recents string. U+001F (unit separator) is not
 * typeable on any keyboard and is stripped from every query before writing, so a stored
 * list always round-trips to exactly the queries that produced it.
 */
private const val SEARCH_RECENTS_SEPARATOR = "\u001F"

/**
 * SE-2 (round 2): the separator between whole encoded saved filters in the
 * stored string. U+001F, the same separator the recents use — an encoded
 * filter never contains it (its fields are U+001E-separated), so a stored
 * list always round-trips to exactly the filters that produced it.
 */
private const val SAVED_SEARCH_FILTERS_SEPARATOR = "\u001F"

/** Trim, drop blanks, strip the separator, dedupe (newest wins), and cap the list. */
internal fun normalizeSearchRecents(values: List<String>): List<String> =
    values.asSequence()
        .map { raw -> raw.filterNot { it == SEARCH_RECENTS_SEPARATOR[0] }.trim() }
        .filter { it.isNotEmpty() }
        .distinct()
        .take(SEARCH_RECENTS_MAX)
        .toList()

internal fun decodeSearchRecents(raw: String?): List<String> {
    if (raw.isNullOrEmpty()) return emptyList()
    return normalizeSearchRecents(raw.split(SEARCH_RECENTS_SEPARATOR))
}

/** The look a first install ships, and the answer for every key this build never wrote. */
internal val DEFAULT_SUBTITLE_STYLE = SubtitleUiSettings()

/**
 * The stored subtitle keys as one style. Every absent, unreadable, or out-of-range value falls
 * back to [DEFAULT_SUBTITLE_STYLE] rather than to a guess, and the result is clamped, so a
 * number an older build could have written still arrives as something both render paths accept.
 */
internal fun subtitleStyleOf(
    sizePercent: Int?,
    bottomFraction: Float?,
    bold: Boolean?,
    textBackground: Boolean?,
    colour: String?,
    font: String? = null,
    edge: String? = null,
    useEmbeddedStyles: Boolean? = null,
): SubtitleUiSettings = SubtitleUiSettings(
    sizePercent = sizePercent ?: DEFAULT_SUBTITLE_STYLE.sizePercent,
    bottomFraction = bottomFraction?.takeIf { it.isFinite() } ?: DEFAULT_SUBTITLE_STYLE.bottomFraction,
    bold = bold ?: DEFAULT_SUBTITLE_STYLE.bold,
    textBackground = textBackground ?: DEFAULT_SUBTITLE_STYLE.textBackground,
    colour = SubtitleColor.fromWire(colour),
    font = SubtitleFont.fromWire(font),
    edge = SubtitleEdge.fromWire(edge),
    useEmbeddedStyles = useEmbeddedStyles ?: DEFAULT_SUBTITLE_STYLE.useEmbeddedStyles,
).clamped()
