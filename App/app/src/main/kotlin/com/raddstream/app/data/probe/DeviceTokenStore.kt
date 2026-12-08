package com.raddstream.app.data.probe

import android.content.Context
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import com.raddstream.app.data.settingsCorruptionHandler
import dagger.hilt.android.qualifiers.ApplicationContext
import java.util.UUID
import javax.inject.Inject
import javax.inject.Singleton
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map

private val Context.probeDeviceTokenDataStore by preferencesDataStore(
    name = "probe_device_token",
    corruptionHandler = settingsCorruptionHandler,
)

/**
 * The per-install device token (design §2): a random UUID generated on
 * first run, stored in app-private prefs, sent as `X-Device-Token`.
 * The server stores only its SHA-256 hash — the token itself is never
 * stored server-side, and it is not linked to any account, phone number
 * or identity. Losing it means nothing: the device mints a new one and
 * starts at low trust. It is never logged, never printed, and never
 * leaves the phone except as that one header.
 */
@Singleton
class DeviceTokenStore @Inject constructor(
    @ApplicationContext private val context: Context,
) : ProbeTokenSource {
    private val dataStore get() = context.probeDeviceTokenDataStore

    /** The stored token, or null when this install has never minted one. */
    suspend fun token(): String? =
        dataStore.data.map { it[DEVICE_TOKEN_KEY]?.takeIf { value -> isUuid(value) } }.first()

    /** The install's token, minting one (a random UUID) the first time. */
    override suspend fun getOrCreate(): String {
        token()?.let { return it }
        val minted = UUID.randomUUID().toString()
        dataStore.edit { preferences ->
            // A second mint racing this one must not overwrite the first:
            // keep whatever is already stored.
            if (preferences[DEVICE_TOKEN_KEY].isNullOrBlank()) {
                preferences[DEVICE_TOKEN_KEY] = minted
            }
        }
        return token() ?: minted
    }

    companion object {
        private val DEVICE_TOKEN_KEY = stringPreferencesKey("device_token")

        internal fun isUuid(value: String): Boolean = try {
            UUID.fromString(value)
            true
        } catch (_: IllegalArgumentException) {
            false
        }
    }
}
