package com.raddstream.app.data

import com.raddstream.app.data.probe.ProbeConfig
import com.raddstream.app.di.CacheScope
import com.raddstream.app.network.DynamicServerDiscovery
import com.raddstream.app.network.models.VipRemoteConfig
import com.raddstream.app.player.AdCadenceGovernor
import com.raddstream.app.repository.CatalogRepository
import java.util.concurrent.atomic.AtomicBoolean
import javax.inject.Inject
import javax.inject.Singleton
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/**
 * The one owner that turns the operator's remote-config body into persisted app switches.
 *
 * Before this existed [com.raddstream.app.network.models.VipRemoteConfig.maintenanceMode] was
 * decoded and then dropped: only the VIP screen ever asked for the body, so a catalog under
 * maintenance stayed fully reachable until someone happened to open that screen. The watcher
 * polls the public endpoint on the app's own clock and writes the answer through
 * [ServerSettingsRepository], which is what every screen observes.
 *
 * Failure policy: a failed or malformed poll leaves the last good answer in place. That is
 * deliberate — a server being restarted is exactly when it cannot serve `/remote-config`
 * either, and flipping the app out of maintenance on a network error would defeat the
 * switch. Only a successful, fully decoded body overwrites stored flags.
 */
@Singleton
class RemoteConfigWatcher @Inject constructor(
    private val catalogRepository: CatalogRepository,
    private val settings: ServerSettingsRepository,
    private val adCadence: AdCadenceGovernor,
    private val discovery: DynamicServerDiscovery,
    @CacheScope private val scope: CoroutineScope,
) {

    private val started = AtomicBoolean(false)

    /** Coalesces tap-spam on a manual refresh: one in-flight re-read at a time. */
    private val refreshing = AtomicBoolean(false)

    /**
     * FIX 9 (Home network calls): the last good remote-config body this
     * watcher fetched, or null before the first successful poll. Home
     * reads this instead of fetching `/remote-config` a second time per
     * open — the watcher already polls it every 5 minutes, so a Home
     * that fetched it too paid the same body twice. A failed or degraded
     * poll leaves the last good body in place, exactly like the flag
     * saves below; StateFlow only emits when the body actually changes,
     * so a quiet poll costs observers nothing.
     */
    private val _lastConfig = MutableStateFlow<VipRemoteConfig?>(null)
    val lastConfig: StateFlow<VipRemoteConfig?> = _lastConfig.asStateFlow()

    /** Idempotent: the Application calls this once, before any screen composes. */
    fun start() {
        if (!started.compareAndSet(false, true)) return
        scope.launch {
            // One-time default migration (2026-11-29, duckdns -> .cc): an
            // install that still carries the old default moves to the
            // faster primary when it probes healthy — before the first
            // poll, so the first poll already goes to .cc. Once per
            // process (this method is idempotent) and once per install in
            // effect (after it writes, the saved host is .cc). It never
            // throws into this loop, never runs on a timer, and never
            // touches a viewer-chosen server — see
            // DynamicServerDiscovery.migrateSavedServerToPrimary. It runs
            // here, at process start before any screen composes and before
            // the deferred download-resume / playback start, so it never
            // fires mid-playback or mid-download.
            runCatching { discovery.migrateSavedServerToPrimary() }
            while (isActive) {
                refreshOnce()
                delay(REFRESH_INTERVAL_MS)
            }
        }
    }

    /**
     * One immediate re-read of `/remote-config`, outside the five-minute loop — the
     * maintenance screen's Retry button. A tap while a refresh is already running is a
     * no-op rather than a second network call; the loop's own tick is not guarded by
     * this flag, so a manual refresh racing the tick can still double-fetch once —
     * harmless, both writes derive from the same endpoint and land the same values.
     * A failed or malformed poll leaves the last good answer in place, exactly like
     * the loop's: a server being restarted cannot serve `/remote-config` either, and
     * flipping the app out of maintenance on a network error would defeat the switch.
     */
    fun refreshNow() {
        if (!refreshing.compareAndSet(false, true)) return
        scope.launch {
            try {
                refreshOnce()
            } finally {
                refreshing.set(false)
            }
        }
    }

    private suspend fun refreshOnce() {
        val config = try {
            catalogRepository.getRemoteConfig()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            // The configured server did not answer. This is the one place the
            // deadman switch is allowed to run: a failure of the poll we
            // already make, on the background scope the loop already owns —
            // never on launch, never on a timer of its own. The switch
            // enforces its own 30-minute cooldown and its own persistence
            // rule (HTTPS may overwrite the saved primary; plain HTTP stays
            // session-only), and it never throws into this loop. A failed
            // poll still leaves the last good answer in place.
            runCatching { discovery.discoverAndPersistWorkingServer() }
            return
        }
        if (!config.success) return
        // A degraded body is a shape guarantee, not the operator's decision:
        // the settings row could not be read, so every switch, price and cap
        // in it is a shipped default. Saving any of it would overwrite the
        // operator's real values with defaults — the fail-open the server's
        // own docstring warns about. Keep the last good config instead.
        if (config.settingsUnavailable) return
        // FIX 9: publish the body for Home (and any other reader) — the
        // watcher is the one owner that fetches it, so a screen that needs
        // the panel feed or the update notice reads this instead of
        // paying a second `/remote-config` call for the same body.
        _lastConfig.value = config
        // MX #9 — `flags.chromecast` IS mirrored now: the cast button exists,
        // so the switch has a feature to take away. The pureCinema pattern
        // exactly: the watcher writes the server's answer, the player reads
        // it live, and a failed poll leaves the last good answer in place.
        val flags = config.featureFlags
        settings.saveRemoteFlags(
            maintenanceMode = config.maintenanceMode,
            downloadsEnabled = flags.downloads,
            sharingEnabled = flags.sharing,
            searchEnabled = flags.search,
            pureCinemaEnabled = flags.pureCinema,
            qualityGateEnabled = flags.qualityGate,
            adsEnabled = config.ads.enabled,
            castEnabled = flags.chromecast,
        )
        // The theme rides the same successful body: a failed poll leaves the
        // last good theme in place, exactly like the switches above.
        settings.saveTheme(config.theme)
        // P1-1: the operator tab list is gone — the tab set is locked in
        // code (PanelTabs) and no `tabs` value rides this body any more.
        // A body that still carries one is ignored at decode time.
        // The disclaimer rides the same body, under the same rule as the
        // theme: a failed poll leaves the last good text in place, and a
        // body that carries no disclaimer (an older deployment, or the
        // operator retracting it) stores empty. Empty is stored as the
        // panel value, and the dialog resolves the shipped default from it
        // at read time — so a cleared panel field falls back to the default
        // text instead of leaving the app with no disclaimer at all.
        settings.saveDisclaimer(config.disclaimer)
        // The free quality cap rides the same body, under the same rule: a
        // failed poll leaves the last good cap in place, and a body that
        // carries no cap (an older deployment) stores the shipped "480p".
        settings.saveFreeQualityCap(config.freeQualityCap)
        // The prober block rides the same body, under the same rule — but
        // only when the body actually carried one. An older deployment
        // that never publishes `probe` must leave the stored config
        // alone: saving shipped defaults over it would silently re-enable
        // a prober the operator turned off, or reset a batch size they set.
        // A malformed block reads as the shipped defaults at resolve time
        // (see ProbeConfig.resolve), never as a crash.
        config.probe?.let { settings.saveProbeConfig(ProbeConfig.resolve(it)) }
        // The caps travel with the switch, and only a body that carries them overrides what this
        // build already enforces — a partial body leaves the shipped 25/12/4 windows in force
        // rather than resetting them to something the operator never asked for.
        //
        // Two bodies can name a cap: the `ads` block this app has always read, and the server's own
        // `engagement.cadence`, which is what `engagement.ad_grant()` enforces server-side. Both
        // are handed over so the policy has one merge point for them rather than every call site
        // picking a favourite.
        //
        // The whole cadence block is guarded because it is the only part of a poll that writes to
        // Room: a locked or half-migrated database must cost the viewer an ad window, not the app.
        // An uncaught throw here would kill the process on the next five-minute tick.
        try {
            adCadence.publishLimits(config.ads, config.engagement)
            if (!config.ads.enabled) {
                // The operator turned the surfaces off, so every window they were enforcing goes
                // with them. Idempotent: a deployment that has never enabled ads costs one DELETE
                // per poll.
                adCadence.clearForDisabledSwitch()
            } else {
                adCadence.refresh()
            }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            // The governor keeps enforcing whatever it already had loaded. Refusing to update the
            // windows is the conservative direction: it cannot invent an impression.
        }
    }

    companion object {
        /** Five minutes: fast enough to notice an operator switch, cheap enough to ignore. */
        const val REFRESH_INTERVAL_MS = 5L * 60_000L
    }
}
