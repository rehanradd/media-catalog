package com.raddstream.app.viewmodel

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Detail-crash hardening (2026-11-28): opening a Detail killed the app
 * about 3 times in 5 on Appetize (build app-debug-2322) — two silent
 * vanishes, one "Radd keeps stopping" dialog, one "Couldn't load this
 * title" that Retry fixed. The investigation found the whole Detail-open
 * path guarded except ONE spot, and found no named throw in code: the
 * failures cluster on first opens in a cold process, not on a title or an
 * entry point. The decisive evidence is the crash trace itself, so this
 * test pins three things in source (the ViewModel needs Hilt repositories
 * to construct, like SearchCrashGuardTest):
 *
 * 1. The one unguarded suspend call — `settingsRepository.kidsModeActive
 *    .first()` in `loadDetail` — is wrapped in `runCatching` with a
 *    `false` default, so a DataStore read failure degrades to "kids mode
 *    off" instead of escaping the launch uncaught and killing the process.
 * 2. The trace reader the diagnosis depends on exists: Telemetry exposes
 *    `readLastCrashTrace`, the debug Diagnostics ViewModel loads it into
 *    its state, and the Diagnostics screen shows it under a Crash tab —
 *    so the next crash on a device the owner holds is readable from
 *    Settings > Diagnostics without adb. Its absence after a silent
 *    vanish is itself the answer (native crash, OOM, or a system kill).
 *
 * UPDATE (2026-11-28, Revyl trace): the trace DID name the throw — a
 * NullPointerException in qualityChipsFor, parameter freeQualityCap null,
 * reached from DetailViewModel init via observeDownloads' first emit.
 * The field was declared BELOW init, so Kotlin's textual-order
 * initialization had not run it yet when the StateFlow emit landed
 * synchronously during init. The kids-mode spot above was NOT the
 * cause (its hardening stays — it is still the right guard), and the
 * trace also falsified the "native crash, empty tab" hypothesis. This
 * test now pins a third thing: the gate fields are declared BEFORE
 * init, so the first emit can never read an uninitialized cap.
 */
class DetailCrashGuardTest {

    private val repoRoot: File by lazy {
        var dir: File? = File("").absoluteFile
        while (dir != null) {
            if (File(dir, "brand.properties").isFile) return@lazy dir
            dir = dir.parentFile
        }
        error("brand.properties not found above ${File("").absolutePath}")
    }

    private fun source(path: String): String {
        val file = File(repoRoot, path)
        assertTrue("missing source file: ${file.path}", file.isFile)
        return file.readText()
    }

    @Test
    fun `the kids-mode read on the Detail-open path never escapes uncaught`() {
        val detail = source(
            "App/app/src/main/kotlin/com/raddstream/app/viewmodel/DetailViewModel.kt",
        )
        assertTrue(
            "kidsModeActive.first() must be wrapped in runCatching",
            "runCatching { settingsRepository.kidsModeActive.first() }" in detail,
        )
        // Exactly one kids-mode read exists on the open path, and it is the
        // wrapped one above — no bare call may remain anywhere in the file.
        assertEquals(
            "one kidsModeActive.first() call in total",
            1,
            Regex("kidsModeActive\\.first\\(\\)").findAll(detail).count(),
        )
    }

    @Test
    fun `the gate fields are declared before init so the first emit cannot read a null cap`() {
        // Detail-crash NPE (2026-11-28, Revyl trace): freeQualityCap was
        // declared BELOW init, so Kotlin's textual-order initialization
        // had not run it when observeDownloads' first StateFlow emit
        // landed synchronously during init — the field was still
        // JVM-default null, and qualityChipsFor threw on its non-null
        // parameter. The ViewModel needs Hilt repositories to construct,
        // so the order is pinned here in source, like the guard above.
        val detail = source(
            "App/app/src/main/kotlin/com/raddstream/app/viewmodel/DetailViewModel.kt",
        )
        val initAt = detail.indexOf("\n    init {")
        assertTrue("DetailViewModel must have an init block", initAt >= 0)
        for (field in listOf("freeQualityCap", "qualityGateEnabled", "serverVip")) {
            val at = detail.indexOf("private var $field")
            assertTrue("$field must be declared in DetailViewModel", at >= 0)
            assertTrue("$field must be declared before init {", at < initAt)
        }
    }

    @Test
    fun `the download banner fields are declared before init so a non-empty first emit cannot read a null set`() {
        // Device-proof crash (7 Dec 2026, Revyl build 2811): opening a
        // detail page for a title with a finished download crashed the app
        // twice ("Radd keeps stopping") — the same textual-order hazard as
        // the 2026-11-28 NPE, one field further down. observeDownloads'
        // first StateFlow emit lands synchronously during init, and
        // updateDownloadBanner runs rows.filter { it.handle in
        // bannerHandles }. bannerHandles was declared BELOW init, still
        // JVM-default null — and the filter predicate only runs when rows
        // is non-empty, so a clean open (no downloads) never touched it
        // and the crash waited for the first finished download.
        val detail = source(
            "App/app/src/main/kotlin/com/raddstream/app/viewmodel/DetailViewModel.kt",
        )
        val initAt = detail.indexOf("\n    init {")
        assertTrue("DetailViewModel must have an init block", initAt >= 0)
        val handlesAt = detail.indexOf("private val bannerHandles")
        assertTrue("bannerHandles must be declared in DetailViewModel", handlesAt >= 0)
        assertTrue("bannerHandles must be declared before init {", handlesAt < initAt)
        val jobAt = detail.indexOf("private var bannerClearJob")
        assertTrue("bannerClearJob must be declared in DetailViewModel", jobAt >= 0)
        assertTrue("bannerClearJob must be declared before init {", jobAt < initAt)
    }

    @Test
    fun `the crash trace is readable from the debug Diagnostics screen`() {
        val telemetry = source(
            "App/app/src/main/kotlin/com/raddstream/app/data/Telemetry.kt",
        )
        assertTrue(
            "Telemetry must expose a last-crash reader",
            "fun readLastCrashTrace" in telemetry,
        )
        val viewModel = source(
            "App/app/src/debug/kotlin/com/raddstream/app/diagnostics/debug/DiagnosticsViewModel.kt",
        )
        assertTrue(
            "the Diagnostics ViewModel must load the trace into state",
            "Telemetry.readLastCrashTrace(appContext)" in viewModel,
        )
        assertTrue(
            "the Diagnostics ViewModel must offer a copy action for the trace",
            "fun copyCrashTrace()" in viewModel,
        )
        val screen = source(
            "App/app/src/debug/kotlin/com/raddstream/app/diagnostics/debug/DiagnosticsScreen.kt",
        )
        assertTrue(
            "the Diagnostics screen must have a Crash tab",
            "diagnostics_tab_crash" in screen,
        )
        assertTrue(
            "the Crash tab must render the trace from state",
            "lastCrashTrace" in screen,
        )
    }
}
