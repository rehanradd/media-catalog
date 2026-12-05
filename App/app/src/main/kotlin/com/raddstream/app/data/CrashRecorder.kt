package com.raddstream.app.data

import android.content.Context
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.ConcurrentLinkedQueue

/**
 * On-device crash + breadcrumb recorder (1-23 hardening, Dec 2026).
 *
 * Why this exists when Crashlytics and Telemetry already record crashes:
 * neither leaves a readable file on the device. Crashlytics needs network
 * and consent; Telemetry keeps only the LAST crash (`last-crash.txt`) and
 * no breadcrumbs — and its diagnostics bus is in-memory, so the record of
 * what the app did just before the crash dies with the process. The 1-23
 * crash (cold start after a download-only cycle) could not be diagnosed
 * from the device at all: Revyl gives no logcat, and there was no file to
 * read. This recorder writes both halves to `filesDir/crashes/`:
 *
 * - `crash-<timestamp>.txt`: one file per uncaught exception (newest 10
 *   kept), with the time, the thread, the full stack trace, and the
 *   breadcrumb trail.
 * - `breadcrumbs.txt`: the last 50 breadcrumb lines, appended as the app
 *   runs, so a later launch can read what happened even when the process
 *   died without an uncaught exception (an OOM or a system kill leaves no
 *   crash file — the breadcrumbs file is the only trace).
 *
 * Installed AFTER CrashReporting (Crashlytics) and Telemetry, so this
 * handler is outermost: it writes its file first, then chains to the
 * previous handler (Telemetry → Crashlytics → the default killer). The
 * chain is never broken and the process is never left alive in a broken
 * state: with no previous handler, the process is killed outright.
 *
 * Everything here is best-effort and never throws: a recorder that crashes
 * the app while recording a crash is worse than no recorder. Every public
 * entry point is wrapped in `runCatching`.
 */
object CrashRecorder {

    private const val DIR_NAME = "crashes"
    private const val BREADCRUMB_FILE = "breadcrumbs.txt"
    private const val CRASH_PREFIX = "crash-"
    private const val MAX_CRASH_FILES = 10
    private const val MAX_BREADCRUMBS = 50
    private const val MAX_BREADCRUMB_FILE_BYTES = 64L * 1024L

    private val breadcrumbs = ConcurrentLinkedQueue<String>()
    private val breadcrumbFileLock = Any()

    @Volatile
    private var appContext: Context? = null

    @Volatile
    private var previousHandler: Thread.UncaughtExceptionHandler? = null

    @Volatile
    private var installed = false

    /**
     * Install the handler. Safe to call twice: the second call is a no-op,
     * so the handler is never wrapped around itself (which would write the
     * crash file twice and chain twice). Must be called after
     * [CrashReporting.install] and [Telemetry.installCrashHandler] — this
     * handler is outermost by design.
     */
    fun install(context: Context) {
        if (installed) return
        installed = true
        appContext = context.applicationContext
        previousHandler = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { thread, error ->
            runCatching { appContext?.let { writeCrashReport(it, thread, error) } }
            val previous = previousHandler
            if (previous != null) {
                previous.uncaughtException(thread, error)
            } else {
                android.os.Process.killProcess(android.os.Process.myPid())
            }
        }
    }

    /**
     * Restore the previous handler and clear the recorder's state. Used by
     * tests; never called in production (a process that un-installs its
     * crash handler has no business running).
     */
    fun uninstall() {
        if (!installed) return
        installed = false
        Thread.setDefaultUncaughtExceptionHandler(previousHandler)
        previousHandler = null
        appContext = null
        breadcrumbs.clear()
    }

    /**
     * One line in the trail leading up to a crash — a launch stage, a
     * ledger load, a download start. Kept in memory (last 50) for the
     * crash file, and appended to `breadcrumbs.txt` so the trail survives
     * a death that never reaches the uncaught-exception handler. A call
     * before [install] still lands in the ring; it only misses the file.
     */
    fun breadcrumb(message: String) {
        val line = "${timeStamp()} $message"
        breadcrumbs.add(line)
        while (breadcrumbs.size > MAX_BREADCRUMBS) breadcrumbs.poll()
        val context = appContext ?: return
        runCatching {
            val dir = File(context.filesDir, DIR_NAME).apply { mkdirs() }
            val file = File(dir, BREADCRUMB_FILE)
            synchronized(breadcrumbFileLock) {
                if (file.exists() && file.length() > MAX_BREADCRUMB_FILE_BYTES) {
                    // Trim, don't grow without bound: keep the last 50 lines
                    // plus this one, so the file stays a trail, not a log.
                    val kept = file.readLines().takeLast(MAX_BREADCRUMBS)
                    file.writeText((kept + line).joinToString("\n") + "\n")
                } else {
                    file.appendText(line + "\n")
                }
            }
        }
    }

    /**
     * A non-fatal exception worth remembering — a corrupt ledger, a failed
     * init that fell back to empty. Recorded as a breadcrumb line, so it
     * rides into the next crash report instead of vanishing into a log.
     */
    fun recordCaught(tag: String, throwable: Throwable) {
        breadcrumb("CAUGHT $tag: ${throwable.javaClass.simpleName}: ${throwable.message}")
    }

    /**
     * Write one crash report and prune old ones. The testable seam: the
     * handler above is a one-liner around this, so tests exercise the file
     * without touching the process-wide handler.
     */
    internal fun writeCrashReport(context: Context, thread: Thread, error: Throwable): File? =
        runCatching {
            val dir = File(context.filesDir, DIR_NAME).apply { mkdirs() }
            val stamp = SimpleDateFormat("yyyyMMdd-HHmmss-SSS", Locale.US).format(Date())
            var file = File(dir, "$CRASH_PREFIX$stamp.txt")
            var suffix = 2
            while (file.exists()) {
                file = File(dir, "$CRASH_PREFIX$stamp-$suffix.txt")
                suffix++
            }
            file.writeText(buildString {
                appendLine("time=${System.currentTimeMillis()}")
                appendLine("thread=${thread.name}")
                appendLine("breadcrumbs:")
                breadcrumbs.forEach { appendLine("  $it") }
                appendLine("---")
                append(error.stackTraceToString())
            })
            pruneOldReports(dir)
            file
        }.getOrNull()

    /** Crash reports, newest first. Empty when no crash was ever recorded. */
    fun listReports(context: Context): List<File> = runCatching {
        val dir = File(context.filesDir, DIR_NAME)
        if (!dir.isDirectory) return emptyList()
        dir.listFiles { file -> file.isFile && file.name.startsWith(CRASH_PREFIX) }
            ?.sortedByDescending { it.name }
            .orEmpty()
    }.getOrDefault(emptyList())

    /** One report's text, or null when it cannot be read. */
    fun readReport(file: File): String? = runCatching {
        file.takeIf { it.isFile }?.readText()?.takeIf { it.isNotBlank() }
    }.getOrNull()

    /** The durable breadcrumb trail, or null when nothing was ever recorded. */
    fun readBreadcrumbs(context: Context): String? = runCatching {
        File(File(context.filesDir, DIR_NAME), BREADCRUMB_FILE)
            .takeIf { it.isFile }
            ?.readText()
            ?.takeIf { it.isNotBlank() }
    }.getOrNull()

    /** Delete every crash report and the breadcrumb trail. Best-effort. */
    fun clearReports(context: Context) {
        runCatching {
            val dir = File(context.filesDir, DIR_NAME)
            if (dir.isDirectory) dir.listFiles()?.forEach { runCatching { it.delete() } }
            breadcrumbs.clear()
        }
    }

    private fun pruneOldReports(dir: File) {
        runCatching {
            val files = dir.listFiles { file -> file.isFile && file.name.startsWith(CRASH_PREFIX) }
                ?.sortedByDescending { it.name }
                .orEmpty()
            files.drop(MAX_CRASH_FILES).forEach { runCatching { it.delete() } }
        }
    }

    private fun timeStamp(): String =
        SimpleDateFormat("HH:mm:ss.SSS", Locale.US).format(Date())
}
