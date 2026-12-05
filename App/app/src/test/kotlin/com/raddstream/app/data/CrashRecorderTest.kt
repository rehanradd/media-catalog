package com.raddstream.app.data

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotSame
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * 1-23 hardening (Dec 2026): the on-device crash + breadcrumb recorder.
 * What these tests pin: a crash writes a readable file under
 * `filesDir/crashes/` (with the thread, the stack trace and the breadcrumb
 * trail), the handler still chains to its predecessor, only the newest 10
 * crash files are kept, and installing twice never double-writes.
 *
 * The handler is invoked directly, exactly like
 * [TelemetryCrashHandlerTest]: a capturing fake stands in as the previous
 * handler, so no process is ever killed in the test worker.
 *
 * Runs on the JVM under Robolectric because this project has no emulator
 * image. Requires an x86_64 runner (robolectric/robolectric#9166).
 */
@RunWith(RobolectricTestRunner::class)
class CrashRecorderTest {

    private val originalHandler = Thread.getDefaultUncaughtExceptionHandler()
    private lateinit var context: Context

    @Before
    fun setUp() {
        context = ApplicationProvider.getApplicationContext()
        // CrashRecorder is process-global state: guarantee a clean slate
        // even if a previous test (in this class or another) installed it
        // and its tearDown never ran — a leaked install makes install()
        // a no-op below, and the handler under test would never be ours.
        CrashRecorder.uninstall()
        CrashRecorder.clearReports(context)
    }

    @After
    fun tearDown() {
        CrashRecorder.uninstall()
        CrashRecorder.clearReports(context)
        Thread.setDefaultUncaughtExceptionHandler(originalHandler)
    }

    /** Install with a capturing fake as the previous handler; returns the fake's catch. */
    private fun installWithFakePrevious(): MutableList<Throwable> {
        val delegated = mutableListOf<Throwable>()
        val fake = Thread.UncaughtExceptionHandler { _, error -> delegated.add(error) }
        Thread.setDefaultUncaughtExceptionHandler(fake)
        CrashRecorder.install(context)
        // The install must actually replace the handler: if a previous
        // install leaked (installed flag stuck), install() is a no-op and
        // the fake stays — the handler under test would never be ours.
        // This assertion names that leak instead of failing later on an
        // empty crash-file list.
        assertNotSame(
            "CrashRecorder.install was a no-op — a previous install leaked",
            fake,
            Thread.getDefaultUncaughtExceptionHandler(),
        )
        return delegated
    }

    private fun invokeInstalledHandler(error: Throwable) {
        val handler = requireNotNull(Thread.getDefaultUncaughtExceptionHandler())
        handler.uncaughtException(Thread("main"), error)
    }

    @Test
    fun `a crash writes a file and still chains to the previous handler`() {
        val delegated = installWithFakePrevious()
        CrashRecorder.breadcrumb("launch: onCreate")

        invokeInstalledHandler(RuntimeException("boom"))

        assertEquals(listOf("boom"), delegated.map { it.message })
        val reports = CrashRecorder.listReports(context)
        assertEquals(1, reports.size)
        val text = CrashRecorder.readReport(reports[0])!!
        assertTrue(text.contains("RuntimeException"))
        assertTrue(text.contains("boom"))
        assertTrue(text.contains("thread=main"))
        assertTrue(text.contains("launch: onCreate"))
    }

    @Test
    fun `recordCaught leaves a breadcrumb for the next crash report`() {
        installWithFakePrevious()
        CrashRecorder.recordCaught("downloads-init", RuntimeException("ledger poison"))

        invokeInstalledHandler(RuntimeException("later boom"))

        val text = CrashRecorder.readReport(CrashRecorder.listReports(context)[0])!!
        assertTrue(text.contains("CAUGHT downloads-init"))
        assertTrue(text.contains("ledger poison"))
    }

    @Test
    fun `breadcrumbs are also durable on disk`() {
        CrashRecorder.install(context)
        CrashRecorder.breadcrumb("downloads: ledger loaded, 3 rows")

        val trail = CrashRecorder.readBreadcrumbs(context)!!
        assertTrue(trail.contains("downloads: ledger loaded, 3 rows"))
    }

    @Test
    fun `only the newest 10 crash files are kept`() {
        repeat(12) { index ->
            CrashRecorder.writeCrashReport(context, Thread("main"), RuntimeException("boom-$index"))
        }

        val reports = CrashRecorder.listReports(context)
        assertEquals(10, reports.size)
    }

    @Test
    fun `listReports and readReport round-trip, and clearReports empties everything`() {
        CrashRecorder.writeCrashReport(context, Thread("main"), RuntimeException("boom"))

        val reports = CrashRecorder.listReports(context)
        assertEquals(1, reports.size)
        assertTrue(CrashRecorder.readReport(reports[0])!!.contains("boom"))

        CrashRecorder.clearReports(context)
        assertTrue(CrashRecorder.listReports(context).isEmpty())
        assertNull(CrashRecorder.readBreadcrumbs(context))
    }

    @Test
    fun `installing twice writes only one crash file`() {
        val delegated = installWithFakePrevious()
        CrashRecorder.install(context)

        invokeInstalledHandler(RuntimeException("boom"))

        assertEquals(1, delegated.size)
        assertEquals(1, CrashRecorder.listReports(context).size)
    }
}
