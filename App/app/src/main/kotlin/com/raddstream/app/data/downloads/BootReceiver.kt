package com.raddstream.app.data.downloads

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import dagger.hilt.android.AndroidEntryPoint
import javax.inject.Inject
import javax.inject.Provider
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

/**
 * Listens for system boot completion and package update events to automatically
 * resume any public downloads that were interrupted by a shutdown.
 *
 * Keeps are deliberately NOT resumed here: a keep transfer resumes only when
 * the app opens and the cache engine runner starts ticking. Resuming keeps from
 * this receiver would need a foreground service (or WorkManager) to survive
 * the broadcast — a single tick launched from `onReceive` dies with the
 * process the moment the broadcast returns, so it would promise a resume it
 * cannot keep. The old comment claimed keeps too; that was the promise, not
 * the behaviour.
 *
 * G9 / A-17 (9 Dec 2026): the resume runs off the broadcast main thread.
 * `onReceive` runs on the main thread, and the ledger parse
 * (SharedPreferences read + Gson parse of the whole download ledger) was
 * the only main-thread I/O the download path had left. Two things move
 * it off: the repo is injected as a [Provider] — the repo parses the
 * ledger in its init, so injecting the repo itself would do the parse on
 * the injecting (main) thread, while the provider defers construction
 * until [Provider.get] runs on the IO scope below — and the resume
 * itself runs in that scope, held alive by `goAsync` until it finishes.
 * A second boot event while one resume is in flight cannot start a
 * duplicate download: `autoResumeInterrupted` only re-queues rows (a
 * second run finds nothing left DOWNLOADING), and the service it starts
 * dedupes by its in-memory queue before anything pumps.
 */
@AndroidEntryPoint
class BootReceiver : BroadcastReceiver() {

    @Inject
    lateinit var repoProvider: Provider<DeviceDownloadsRepository>

    // The download service's own scope shape, mirrored: the resume is
    // process-lifetime work on the IO dispatcher, not broadcast work.
    private val receiverScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    override fun onReceive(context: Context, intent: Intent?) {
        val action = intent?.action ?: return
        if (action == Intent.ACTION_BOOT_COMPLETED || action == Intent.ACTION_MY_PACKAGE_REPLACED) {
            // goAsync keeps the process alive for the resume: without it
            // the broadcast returns and the process is killable before
            // the IO coroutine runs. Guarded — a receiver that cannot go
            // async still resumes, it just cannot promise the process
            // stays up for it.
            val pending = runCatching { goAsync() }.getOrNull()
            receiverScope.launch {
                try {
                    repoProvider.get().autoResumeInterrupted()
                } finally {
                    runCatching { pending?.finish() }
                }
            }
        }
    }
}
