package com.raddstream.app.data.probe

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.PowerManager
import com.raddstream.app.brand.Brand
import com.raddstream.app.data.downloads.DeviceDownloadState
import com.raddstream.app.data.downloads.DeviceDownloadsRepository
import dagger.hilt.android.qualifiers.ApplicationContext
import javax.inject.Inject
import javax.inject.Singleton

/**
 * Everything the coordinator needs from the device, behind an interface
 * so the coordinator's decisions are unit-testable without Android.
 */
interface ProbeEnvironment {
    fun hasInternet(): Boolean
    fun isBatterySaverOn(): Boolean
    fun isPlaybackActive(): Boolean
    fun isDownloadActive(): Boolean
    fun deviceForm(): String
    fun appVersion(): String
    fun nowMs(): Long
}

@Singleton
class AndroidProbeEnvironment @Inject constructor(
    @ApplicationContext private val context: Context,
    private val downloadsRepository: DeviceDownloadsRepository,
) : ProbeEnvironment {

    override fun hasInternet(): Boolean {
        val manager = context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
            ?: return false
        val network = manager.activeNetwork ?: return false
        val capabilities = manager.getNetworkCapabilities(network) ?: return false
        // Any internet counts — mobile data included (owner order: no
        // Wi-Fi filter). A VPN or other transport with INTERNET counts.
        return capabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
    }

    /** The only pause besides "no internet" (design §5): Battery Saver on. */
    override fun isBatterySaverOn(): Boolean {
        val manager = context.getSystemService(Context.POWER_SERVICE) as? PowerManager
            ?: return false
        return manager.isPowerSaveMode
    }

    override fun isPlaybackActive(): Boolean = ProbePlaybackGate.isPlaybackActive

    /** A download in flight also yields: the probe never competes with a keep. */
    override fun isDownloadActive(): Boolean =
        downloadsRepository.downloads.value.any { it.state == DeviceDownloadState.DOWNLOADING }

    /** Coarse class only — `phone` | `tablet` — never a model or an id. */
    override fun deviceForm(): String {
        val smallestDp = context.resources.configuration.smallestScreenWidthDp
        return if (smallestDp >= 600) "tablet" else "phone"
    }

    override fun appVersion(): String = Brand.versionName

    override fun nowMs(): Long = System.currentTimeMillis()
}
