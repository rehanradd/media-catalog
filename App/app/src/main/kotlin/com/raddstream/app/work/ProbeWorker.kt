package com.raddstream.app.work

import android.content.Context
import androidx.hilt.work.HiltWorker
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkerParameters
import com.raddstream.app.data.probe.ProbeCoordinator
import dagger.assisted.Assisted
import dagger.assisted.AssistedInject
import java.util.concurrent.TimeUnit

/**
 * The device prober's background slice (design §5): the WorkManager half
 * of the prober. The foreground-session prober (started by the
 * Application) does most of the work while the app is open; this worker
 * covers the device that is used rarely, or whose session slice yielded
 * to playback.
 *
 * Constraints, deliberately: network-connected ONLY. There is NO
 * Wi-Fi-only constraint and NO charging constraint (owner order 01:45
 * PKT 8 Dec — probes run whenever the app is in use with internet on,
 * mobile data included). The coordinator itself enforces the rest: the
 * kill switch, the user toggle, the frequency cadence, the daily cap,
 * the 5-minute batch interval, and the 429 back-off — so a worker run
 * that has nothing to do is a cheap no-op, and a failure never retries:
 * the next run, or the next launch, covers it (the same rule
 * [CatalogWarmWorker] follows).
 */
@HiltWorker
class ProbeWorker @AssistedInject constructor(
    @Assisted appContext: Context,
    @Assisted workerParams: WorkerParameters,
    private val coordinator: ProbeCoordinator,
) : CoroutineWorker(appContext, workerParams) {

    override suspend fun doWork(): Result = runCatching {
        coordinator.runBackgroundSlice()
    }.fold(
        onSuccess = { Result.success() },
        onFailure = { Result.success() },
    )

    companion object {
        const val UNIQUE_NAME = "device-probe"

        /** Every 6 hours, when the device has any internet at all. */
        fun request() = PeriodicWorkRequestBuilder<ProbeWorker>(6, TimeUnit.HOURS)
            .setConstraints(
                Constraints.Builder()
                    .setRequiredNetworkType(NetworkType.CONNECTED)
                    .build(),
            )
            .build()
    }
}
