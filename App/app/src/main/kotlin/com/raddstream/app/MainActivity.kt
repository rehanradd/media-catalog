package com.raddstream.app

import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.Image
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.Surface
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import androidx.core.view.WindowInsetsControllerCompat
import androidx.core.view.doOnPreDraw
import com.raddstream.app.brand.Brand
import com.raddstream.app.data.RemoteConfigWatcher
import com.raddstream.app.data.RemoteFeatures
import com.raddstream.app.data.ServerSettingsRepository
import com.raddstream.app.data.Telemetry
import com.raddstream.app.data.cache.ConnectivityProbe
import com.raddstream.app.data.cache.NetworkClass
import com.raddstream.app.network.models.PanelDisclaimer
import com.raddstream.app.network.models.PanelTheme
import com.raddstream.app.player.DataSaver
import com.raddstream.app.ui.navigation.DeepLink
import com.raddstream.app.ui.navigation.DeepLinks
import com.raddstream.app.ui.navigation.LocalVideoOpen
import com.raddstream.app.ui.navigation.Screen
import com.raddstream.app.ui.navigation.RaddStreamNavGraph
import com.raddstream.app.ui.navigation.StartDestination
import com.raddstream.app.update.InAppUpdate
import com.raddstream.app.ui.navigation.resolveStartDestination
import com.raddstream.app.ui.screens.AnalyticsConsentDialog
import com.raddstream.app.ui.screens.DisclaimerDialog
import com.raddstream.app.ui.screens.MaintenanceScreen
import com.raddstream.app.ui.theme.RaddStreamTheme
import com.raddstream.app.ui.theme.parseAccentHex
import com.raddstream.app.ui.theme.resolveThemeDark
import dagger.hilt.android.AndroidEntryPoint
import javax.inject.Inject
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch

/**
 * Single-activity host.
 * Routes an install that has never been asked what it watches to the
 * region screen, and everyone else straight to the catalog — the server
 * is never a gate on the way in (popup cleanup, 26 Nov 2026): a dead or
 * slow default lands on Home, where the catalog load retries and the
 * offline ErrorState offers Retry and "Change server address".
 *
 * This activity also owns the app-wide theme, which is why the wallpaper-colour
 * preference is read *here*: it is the only place where the answer can reach
 * [RaddStreamTheme] before any screen paints.
 *
 * And it is the one door a video file handed over by another app comes through — cold start and
 * warm start alike. Which intent that counts as, and what the file gets called, is
 * [LocalVideoOpen]'s rule, not this activity's; what lives here is the reading of the Intent and
 * the holding of the request until there is a back stack to put it on.
 */
@AndroidEntryPoint
class MainActivity : ComponentActivity() {
    @Inject
    lateinit var serverSettingsRepository: ServerSettingsRepository

    @Inject
    lateinit var remoteConfigWatcher: RemoteConfigWatcher

    /**
     * A file another app asked us to play, waiting for the graph that can route it. It is
     * composition state on the activity, not a local in [setContent], because the cold-start
     * intent lands before the nav graph exists: the server address is read asynchronously, so
     * the first frame this activity paints is often the spinner, and an open kept only in the
     * composition would be gone by the time there is a back stack to push onto.
     */
    private var pendingLocalOpen by mutableStateOf<LocalVideoOpen?>(null)

    /** Makes two opens of one file two requests; see [LocalVideoOpen.from]. */
    private var localOpenNonce = 0L

    /**
     * NAV-5: a `radd://` link this app was opened with, parsed by [DeepLinks.parse]
     * and waiting for the graph that can route it — mirroring [pendingLocalOpen].
     * A link that parses to nothing waits separately as the raw URI, for the
     * catch-all dead-link destination: a link that leads nowhere says so,
     * instead of silently opening Home.
     */
    private var pendingDeepLink by mutableStateOf<DeepLink?>(null)
    private var pendingUnknownDeepLink by mutableStateOf<String?>(null)

    /**
     * Free launch: a panel change lands live. The watcher already polls
     * /remote-config every 5 minutes, but a flip made while the app sits
     * in the background would wait for the next tick — coming back to the
     * foreground re-checks now, so the paywall surfaces appear or vanish
     * on return. refreshNow() coalesces (one in-flight fetch at a time),
     * and a failed or degraded fetch keeps the last good config, so a
     * resume never flashes the wrong state.
     */
    override fun onResume() {
        super.onResume()
        remoteConfigWatcher.refreshNow()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        takeLocalVideoFrom(intent)
        takeDeepLinkFrom(intent)
        enableEdgeToEdge()
        // Feel-instant S7 — Startup diet: the first frame is the starter's
        // pistol for the deferred half of `Application.onCreate` (cache
        // engine, LAN share, membership read, download resume — see
        // `RaddStreamApplication.startDeferredComponents`). `doOnPreDraw`
        // fires once, before the first frame is drawn, and waits for the
        // decor view to attach first, so this cannot miss on a cold start;
        // posting from it runs the starts after that frame's traversal, so
        // none of their work can delay the paint itself. A process that
        // never draws a frame still starts them via the Application's own
        // fallback timer, and the exactly-once guard makes a double trigger
        // a no-op either way.
        window.decorView.doOnPreDraw {
            window.decorView.post {
                (application as? RaddStreamApplication)?.startDeferredComponents()
            }
        }
        setContent {
            // Collected as composition state, not snapshotted once: flipping the Settings switch
            // must recompose the theme live, and a `first()` here would freeze whatever the store
            // said at cold start and make the toggle look broken until the process restarted.
            //
            // `collectAsState` rather than `collectAsStateWithLifecycle` because this project never
            // declares lifecycle-runtime-compose (only lifecycle-viewmodel-compose, whose POM lists
            // runtime-compose under <dependencyManagement>, which does not put it on the classpath).
            // Every screen here uses collectAsState; matching them beats relying on an artifact that
            // is not in the version catalog.
            //
            // The seed is Brand.schemeDynamicColorDefault, i.e. exactly what RaddStreamTheme would
            // have painted before this collection existed — a slow store changes nothing on frame 1.
            val brandSeed = Brand.schemeDynamicColorDefault
            val dynamicColorPreference: Flow<Boolean> = remember(serverSettingsRepository) {
                serverSettingsRepository.dynamicColorEnabled
                    // A DataStore read that throws (corrupt file, disk failure) must not kill the
                    // activity mid-setContent. Handled the same way as the try/catch around
                    // the region read below: hold the brand default, let the app open.
                    // What is NOT protected: the exception is swallowed here, so a store that keeps
                    // failing means this toggle can never take effect for the life of the process,
                    // and nothing on screen will ever say so out loud.
                    .catch { emit(brandSeed) }
            }
            val dynamicColorRequested by dynamicColorPreference.collectAsState(initial = brandSeed)

            // The operator's maintenance switch, mirrored into DataStore by RemoteConfigWatcher.
            // Seeded `false` so a cold start paints the app it always painted; the flag can only
            // ever take the user out of the catalog, never hold them at a spinner while it loads.
            val maintenancePreference: Flow<Boolean> = remember(serverSettingsRepository) {
                serverSettingsRepository.maintenanceMode.catch { emit(false) }
            }
            val underMaintenance by maintenancePreference.collectAsState(initial = false)

            // The operator's feature board, as one snapshot for the same reason it is written as
            // one DataStore edit: a tab bar that hides Search while the Settings card still offers
            // Downloads has answered two different server replies. Seeded all-on, so a cold start
            // paints the app every deployment has always shipped, and a store that cannot answer
            // takes features away from nobody.
            val featuresPreference: Flow<RemoteFeatures> = remember(serverSettingsRepository) {
                serverSettingsRepository.remoteFeatures.catch { emit(RemoteFeatures()) }
            }
            val operatorFeatures by featuresPreference.collectAsState(initial = RemoteFeatures())

            // The operator's theme, mirrored into DataStore by RemoteConfigWatcher.
            // Seeded with the app's own defaults (dark, brand accent, hero on) so a
            // cold start paints the app it always painted; a store that cannot
            // answer takes no theme away from anybody.
            val themePreference: Flow<PanelTheme> = remember(serverSettingsRepository) {
                serverSettingsRepository.themeSettings.catch { emit(PanelTheme()) }
            }
            val operatorTheme by themePreference.collectAsState(initial = PanelTheme())

            // The viewer's own autoplay-previews switch (plan §5 step 10): it gates the
            // Home hero alongside the operator's theme flag — either one off stops the
            // carousel. Seeded on, matching the hero's own default.
            val autoplayPreviewsPreference: Flow<Boolean> = remember(serverSettingsRepository) {
                serverSettingsRepository.autoplayPreviews.catch { emit(true) }
            }
            val autoplayPreviews by autoplayPreviewsPreference.collectAsState(initial = true)

            // Data Saver mode (Dec 2026): the hero's autoplay is also gated
            // by Data Saver — on mobile data with Data Saver on, the hero
            // stays still (a moving hero is a video the viewer never asked
            // for, burning the data they are trying to save). The network
            // is read live at composition time, so a Wi-Fi join or a
            // Data Saver toggle re-evaluates the gate on the next frame.
            val dataSaverPreference: Flow<Boolean> = remember(serverSettingsRepository) {
                serverSettingsRepository.dataSaver.catch { emit(true) }
            }
            val dataSaver by dataSaverPreference.collectAsState(initial = true)
            val autoplayPreviewsEffective = DataSaver.autoplayAllowed(
                autoplayOn = autoplayPreviews,
                dataSaver = dataSaver,
                onWifi = ConnectivityProbe.current(this@MainActivity) == NetworkClass.WIFI,
            )

            // MX #7 — Kids Lock: whether Kids Mode is on. Seeded off, so a
            // cold start paints the app it always painted; a store that
            // cannot answer takes nobody into kids mode by accident. The
            // graph reads it to shrink the bar and gate Settings; the
            // ViewModels read the same flow to filter what lists.
            val kidsModePreference: Flow<Boolean> = remember(serverSettingsRepository) {
                serverSettingsRepository.kidsModeActive.catch { emit(false) }
            }
            val kidsModeActive by kidsModePreference.collectAsState(initial = false)

            // The operator's disclaimer, mirrored into DataStore by RemoteConfigWatcher,
            // and the version this install has already accepted. The stored value is
            // the panel value; `effective()` resolves the shipped default when the
            // panel has published nothing, so the text is never blank — a cold
            // start shows the default once, exactly as a first run should.
            // `disclaimerSeenVersion` starts null and is filled by the collect
            // below, the same known-flag pattern the analytics answer uses:
            // until the stored version lands, nothing is shown, so a viewer
            // who already accepted never sees the dialog flash for one frame.
            val disclaimerPreference: Flow<PanelDisclaimer> = remember(serverSettingsRepository) {
                serverSettingsRepository.disclaimer.catch { emit(PanelDisclaimer()) }
            }
            val disclaimer by disclaimerPreference.collectAsState(initial = PanelDisclaimer())
            val effectiveDisclaimer = disclaimer.effective()
            var disclaimerSeenVersion by remember { mutableStateOf<Int?>(null) }
            LaunchedEffect(Unit) {
                serverSettingsRepository.disclaimerSeenVersion
                    // 1-22: a DataStore read that throws (corrupt file, disk
                    // failure) must not kill the activity mid-setContent —
                    // same guard as the seven flows above. A torn file reads
                    // as "never seen", so the disclaimer shows once, exactly
                    // as on a fresh install.
                    .catch { emit(-1) }
                    .collect { disclaimerSeenVersion = it }
            }
            val activityScope = rememberCoroutineScope()

            // Tracking A asks once, the first time the app runs after this
            // build: share anonymous totals, or not. Null means never asked.
            // The answer is collected in a LaunchedEffect rather than a
            // collectAsState so the dialog cannot flash on launch for a
            // viewer who already answered: until the first emission lands,
            // `analyticsConsentKnown` is false and nothing shows.
            var analyticsConsent by remember { mutableStateOf<Boolean?>(null) }
            var analyticsConsentKnown by remember { mutableStateOf(false) }
            // B5: "Skip for now" hides the sheet for this launch only — the
            // answer stays null, so the sheet asks again on the next launch.
            // Without this flag a skip would re-show the sheet on the next
            // recomposition, since null is still the "never asked" state.
            // Frame-audit O1 (29 Nov 2026): the skip is ALSO persisted
            // with a timestamp — the in-memory flag alone died with the
            // process, so a warm start re-asked the question. A skip now
            // re-arms the dialog only after three days, never on the next
            // launch.
            var consentSkippedThisLaunch by rememberSaveable { mutableStateOf(false) }
            var analyticsConsentSkippedAt by remember { mutableStateOf<Long?>(null) }
            LaunchedEffect(Unit) {
                serverSettingsRepository.analyticsConsent
                    // 1-22: same guard as above — a torn file reads as
                    // "never asked", so the totals dialog shows once,
                    // exactly as on a fresh install.
                    .catch { emit(null) }
                    .collect { answer ->
                        analyticsConsent = answer
                        analyticsConsentKnown = true
                    }
            }
            LaunchedEffect(Unit) {
                serverSettingsRepository.analyticsConsentSkippedAt
                    // 1-22: same guard as above — a torn file reads as
                    // "never skipped".
                    .catch { emit(null) }
                    .collect { at ->
                        analyticsConsentSkippedAt = at
                    }
            }

            // F26 (Batch B): the status-bar and navigation-bar icons follow
            // the app theme, not the system default. enableEdgeToEdge()
            // leaves both bars transparent, so a dark app on a light system
            // bar — or the reverse after a theme flip in Settings — left
            // the clock and battery unreadable against the app behind them.
            // Recomputed on every recomposition, so a theme change flips
            // the icons with the paint, not on the next cold start.
            val darkTheme = resolveThemeDark(operatorTheme.mode, isSystemInDarkTheme())
            SideEffect {
                val controller = WindowInsetsControllerCompat(window, window.decorView)
                controller.isAppearanceLightStatusBars = !darkTheme
                controller.isAppearanceLightNavigationBars = !darkTheme
            }

            RaddStreamTheme(
                darkTheme = darkTheme,
                dynamicColor = effectiveDynamicColor(dynamicColorRequested, operatorTheme.dynamicColor),
                accent = parseAccentHex(operatorTheme.accent),
            ) {
                var startDestination by remember { mutableStateOf<String?>(null) }
                LaunchedEffect(Unit) {
                    // Popup cleanup (26 Nov 2026): no silent probe, no Setup
                    // gate. The first route is decided by the region answer
                    // alone — a dead or slow server is Home-with-retry now,
                    // never a "Connect" screen before the viewer can watch.
                    val destination = resolveStartDestination(
                        // First install after the server is connected gets one chance to say what
                        // they watch; a store that cannot answer is treated as "already asked",
                        // because onboarding is a convenience and must never become the door.
                        regionUnanswered = regionChoiceUnanswered(serverSettingsRepository),
                    )
                    startDestination = when (destination) {
                        StartDestination.Region -> Screen.Region.route
                        StartDestination.Home -> Screen.Home.route
                    }
                }

                Surface(
                    modifier = Modifier.fillMaxSize(),
                    color = MaterialTheme.colorScheme.background,
                ) {
                    var changingServer by remember { mutableStateOf(false) }
                    LaunchedEffect(underMaintenance) {
                        // Leave the escape behind as soon as the notice clears, so a server that
                        // goes back into maintenance cannot be outrun by a stale flag here.
                        if (!underMaintenance) changingServer = false
                    }
                    val destination = startDestination
                    // First-run (video audit #4): the disclaimer is the
                    // first thing a new viewer meets, alone. Until it is
                    // settled, the nav graph is held back — on a first
                    // install the graph's first route is the Content
                    // Preference (Region) screen, and composing the graph
                    // under the dialog is exactly the overlap the audit
                    // caught: disclaimer text colliding with the
                    // preference cards, "I understand" over "Done"/"Skip".
                    // The branded loading screen is the only backdrop
                    // while the dialog is up, so nothing can collide
                    // with it; accepting the disclaimer releases the
                    // graph, which then opens on Region as before. A
                    // null stored version (not yet read) is not
                    // unsettled — the graph opens as it does today, and
                    // the dialog lands when the read arrives — so a
                    // store that cannot answer never becomes a wall.
                    val disclaimerUnsettled = disclaimerSeenVersion != null &&
                        disclaimerSeenVersion != effectiveDisclaimer.version
                    when {
                        // The notice outranks routing — but it must not outrank the address field.
                        // The inventory (M-MON-06) asks for navigation blocked "except Settings",
                        // and this is the screen that changes which server the app talks to, so a
                        // wrongly flagged deployment stays survivable instead of becoming a brick.
                        underMaintenance && !changingServer -> MaintenanceScreen(
                            onChangeServer = {
                                startDestination = Screen.Setup.route
                                changingServer = true
                            },
                            // Retry re-reads /remote-config now; when the operator has
                            // lifted the switch the same maintenanceMode flow flips false
                            // and this branch clears by itself — no navigation needed.
                            onRetry = { remoteConfigWatcher.refreshNow() },
                        )
                        // Session 120: the wait before the first route used to be
                        // a bare spinner on black, which on a slow first install
                        // reads as a dead app. Branded loading screen instead:
                        // the mark, the name, the spinner.
                        destination == null || disclaimerUnsettled -> Column(
                            modifier = Modifier.fillMaxSize(),
                            verticalArrangement = Arrangement.Center,
                            horizontalAlignment = Alignment.CenterHorizontally,
                        ) {
                            Image(
                                painter = painterResource(R.drawable.ic_logo_mark),
                                contentDescription = null,
                                modifier = Modifier.size(96.dp),
                            )
                            Text(
                                text = Brand.name,
                                style = MaterialTheme.typography.headlineMedium,
                                color = MaterialTheme.colorScheme.onBackground,
                                modifier = Modifier.padding(top = 16.dp, bottom = 24.dp),
                            )
                            CircularProgressIndicator()
                            Text(
                                text = stringResource(R.string.app_loading),
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.padding(top = 16.dp),
                            )
                        }
                        else -> RaddStreamNavGraph(
                            startDestination = destination,
                            features = operatorFeatures,
                            theme = operatorTheme,
                            autoplayPreviews = autoplayPreviewsEffective,
                            kidsMode = kidsModeActive,
                            // First-run (video audit #11): leaving Home
                            // closes the onboarding window, so the Pick 3
                            // card can only ever appear on the first Home
                            // visit. Persisted, so a relaunch after leaving
                            // Home keeps the window closed.
                            onLeaveHome = {
                                activityScope.launch {
                                    runCatching {
                                        serverSettingsRepository.setOnboardingSeen(true)
                                    }
                                }
                            },
                            openRequest = pendingLocalOpen,
                            onOpenConsumed = { pendingLocalOpen = null },
                            deepLinkRequest = pendingDeepLink,
                            onDeepLinkConsumed = { pendingDeepLink = null },
                            unknownDeepLink = pendingUnknownDeepLink,
                            onUnknownDeepLinkConsumed = { pendingUnknownDeepLink = null },
                        )
                    }
                    // The disclaimer outranks every screen but the maintenance
                    // notice above: it is the one thing the viewer must read
                    // before watching, once per published version. It cannot
                    // be dismissed without tapping "I understand" — a
                    // disclaimer you can swipe away unread is not one. The
                    // one other way out is Decline, which says plainly why
                    // and closes the app: agreeing is the price of using it.
                    if (disclaimerSeenVersion != null && disclaimerSeenVersion != effectiveDisclaimer.version) {
                        DisclaimerDialog(
                            disclaimer = effectiveDisclaimer,
                            confirmLabel = "I understand",
                            onConfirm = {
                                activityScope.launch {
                                    serverSettingsRepository.acceptDisclaimer(effectiveDisclaimer.version)
                                }
                            },
                            onDismissRequest = {},
                            dismissLabel = "Decline",
                            onDecline = {
                                Toast.makeText(
                                    this@MainActivity,
                                    "You need to accept the disclaimer to use the app.",
                                    Toast.LENGTH_LONG,
                                ).show()
                                finish()
                            },
                        )
                    }
                    // Tracking A: the one question before anything is
                    // counted. Both buttons are answers — and B5 adds a
                    // visible "Skip for now" that answers nothing: the sheet
                    // hides for this launch and asks again on the next one,
                    // so first open reaches the catalog in one tap. Answering
                    // refreshes the telemetry snapshot at once, so a "yes"
                    // turns the headers on without a restart and a "no"
                    // leaves the app exactly as it was.
                    // Session 121 (P-21): the question used to appear over whatever
                    // the first paint was — on a first install, over the genre
                    // picker, before the viewer had seen anything of the app. It
                    // now waits until Home is the destination, so the first thing
                    // a viewer meets is the app, not a question; a first-run
                    // viewer answers it on the next launch instead. (The branded
                    // loading screen from Session 120 already covers the wait
                    // before any route exists.)
                    // Session 122: it also waits for the disclaimer to be
                    // settled — the two dialogs used to stack on a first
                    // install, the analytics question over the terms. The
                    // disclaimer is settled when the stored version equals
                    // the effective one; a null stored version (not yet
                    // read) is not settled.
                    // Frame-audit O1: ask once ever. An answered dialog
                    // (Allow / Don't allow) never returns; a skipped one
                    // returns at most once more, and only after three days
                    // — never on the next launch or warm start.
                    val skipCooldownActive = analyticsConsentSkippedAt?.let { skippedAt ->
                        System.currentTimeMillis() - skippedAt <
                            ServerSettingsRepository.ANALYTICS_SKIP_REASK_DELAY_MS
                    } ?: false
                    if (analyticsConsentKnown && analyticsConsent == null && destination == Screen.Home.route &&
                        disclaimerSeenVersion == effectiveDisclaimer.version && !consentSkippedThisLaunch &&
                        !skipCooldownActive) {
                        AnalyticsConsentDialog(
                            onAccept = {
                                activityScope.launch {
                                    serverSettingsRepository.saveAnalyticsConsent(true)
                                    Telemetry.refresh(serverSettingsRepository)
                                }
                            },
                            onDecline = {
                                activityScope.launch {
                                    serverSettingsRepository.saveAnalyticsConsent(false)
                                    Telemetry.refresh(serverSettingsRepository)
                                }
                            },
                            onSkip = {
                                consentSkippedThisLaunch = true
                                activityScope.launch {
                                    serverSettingsRepository.saveAnalyticsConsentSkipped()
                                }
                            },
                        )
                    }
                }
            }
        }
    }

    override fun onDestroy() {
        // The flexible-update listener lives in InAppUpdate; a leaked Play
        // listener survives the activity, so it is unregistered here.
        InAppUpdate.onDestroy()
        super.onDestroy()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        // The activity is declared `launchMode=singleTop`, so a second file opened from a file
        // manager while the app is alive arrives here instead of starting another activity — and
        // without this the second file a viewer opens would silently stay the first one on screen.
        setIntent(intent)
        takeLocalVideoFrom(intent)
        takeDeepLinkFrom(intent)
    }

    /**
     * NAV-5: one `radd://` Intent in, one parsed link out. Only VIEW intents on
     * our own scheme are links; anything else is another app's business (a file
     * open, a share) and [takeLocalVideoFrom] owns it. A URI [DeepLinks.parse]
     * cannot read is not dropped — it waits as the raw string for the dead-link
     * destination.
     */
    private fun takeDeepLinkFrom(source: Intent?) {
        val data = source?.data ?: return
        if (source.action != Intent.ACTION_VIEW) return
        if (data.scheme?.lowercase() != Brand.deepLinkScheme.lowercase()) return
        val uri = data.toString()
        when (val parsed = DeepLinks.parse(uri)) {
            null -> pendingUnknownDeepLink = uri
            else -> pendingDeepLink = parsed
        }
    }

    /**
     * One Intent in, one route out. Nothing is decided here: [LocalVideoOpen] owns which intent
     * becomes a play request, which scheme may be played at all, and what the file is called, so
     * the manifest's advertised filter and this activity's behaviour are the same rule rather
     * than two that have to be kept in step by hand.
     */
    private fun takeLocalVideoFrom(source: Intent?) {
        val data = source?.data ?: return
        val open = LocalVideoOpen.from(
            scheme = data.scheme,
            address = data.toString(),
            mimeType = source.type ?: resolvedType(data),
            lastPathSegment = data.lastPathSegment,
            nonce = ++localOpenNonce,
        ) ?: return
        pendingLocalOpen = open
    }

    /**
     * The provider's own idea of what a `content://` row holds, for the sender that declared no
     * type. A provider this app may not read throws, and an unreadable file is a file we do not
     * play — it is not a reason for another app's Intent to crash this activity before it has
     * painted a frame.
     */
    private fun resolvedType(data: Uri): String? = try {
        contentResolver.getType(data)
    } catch (_: Exception) {
        null
    }
}

/**
 * The switch asks; [Brand.dynamicColorAllowed] decides.
 *
 * Effective colour = `storedEnabled && brandAllows`, and the AND is the whole point: with
 * `features.dynamic_color=false` in brand.properties the identity is pinned, so a viewer who
 * flips "Dynamic colour from wallpaper" gets nothing back. That is not a bug to fix here —
 * Theme.kt's policy block says the wallpaper must not get to repaint `primary`, and a user
 * preference that outranked the brand file would be the same violation from the other side.
 *
 * What this does NOT protect: [Brand.schemeDynamicColorDefault] stays the theme's own default, so
 * a re-skin shipping `features.dynamic_color=true` makes this same toggle live without any code
 * change. Android 12+ is still enforced inside RaddStreamTheme; pre-S devices get the brand scheme
 * no matter what both flags say.
 *
 * The panel's theme permission ANDs in as well: the operator can switch dynamic colour off for
 * every phone at once, and a viewer who turned it on still gets the brand scheme until the
 * operator allows it again.
 */
private fun effectiveDynamicColor(storedEnabled: Boolean, panelAllowed: Boolean): Boolean =
    storedEnabled && Brand.dynamicColorAllowed && panelAllowed

/**
 * Whether this install has never been through the region screen.
 *
 * `userRegion` cannot answer that on its own: it normalizes an absent key to
 * [com.raddstream.app.data.UserRegion.DEFAULT], so "nobody chose" and "a viewer chose the default
 * card" are the same stored value. The separate recorded-flag is what distinguishes them, and it
 * is the only reason a first install opens once and never again.
 *
 * A store that throws reads as "already asked". Onboarding decides which print leads a list; it is
 * not required to reach the catalog, so a failing read must not become a wall.
 */
private suspend fun regionChoiceUnanswered(settings: ServerSettingsRepository): Boolean =
    try {
        !settings.regionChoiceRecorded.first()
    } catch (_: Exception) {
        false
    }
