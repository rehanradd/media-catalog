package com.raddstream.app.data

import android.app.Application
import android.content.Context
import androidx.test.core.app.ApplicationProvider
import com.raddstream.app.data.local.AdCadenceDao
import com.raddstream.app.data.local.AdCadenceEntity
import com.raddstream.app.network.ApiProvider
import com.raddstream.app.network.DynamicServerDiscovery
import com.raddstream.app.network.RaddStreamApi
import com.raddstream.app.network.models.VipRemoteConfig
import com.raddstream.app.player.AdCadenceGovernor
import com.raddstream.app.player.AdInventory
import com.raddstream.app.player.AdSwitch
import com.raddstream.app.player.AdSurface
import com.raddstream.app.player.FixedAdWallClock
import com.raddstream.app.repository.CatalogRepository
import java.lang.reflect.Proxy
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * FIX 9 (Home network calls): the watcher publishes the remote-config
 * body it fetches, so Home reads the watcher's body instead of fetching
 * `/remote-config` a second time per open.
 *
 * These pin the publish rule: a successful poll publishes the body; an
 * unsuccessful poll and a degraded body (settings unavailable) publish
 * nothing and leave the last good body in place; a later good poll
 * replaces the body. Same fixture shape as
 * [RemoteConfigWatcherDiscoveryTest] — a plain Application (no
 * RaddStreamApplication), so the real watcher never starts in this JVM.
 */
@RunWith(RobolectricTestRunner::class)
@Config(application = Application::class)
class RemoteConfigWatcherLastConfigTest {

    private class FakeDao : AdCadenceDao {
        override suspend fun all(): List<AdCadenceEntity> = emptyList()
        override suspend fun put(row: AdCadenceEntity) = Unit
        override suspend fun clear() = Unit
    }

    private class FakeSwitch : AdSwitch {
        override suspend fun adsEnabled(): Boolean = false
    }

    private class FakeInventory : AdInventory {
        override fun canFill(surface: AdSurface): Boolean = false
    }

    /** A provider whose API answers `getRemoteConfig` with the current body. */
    private class ConfigProvider(
        settings: ServerSettingsRepository,
        var config: VipRemoteConfig,
    ) : ApiProvider(settings) {
        override suspend fun current(): RaddStreamApi = Proxy.newProxyInstance(
            RaddStreamApi::class.java.classLoader,
            arrayOf(RaddStreamApi::class.java),
        ) { _, method, _ ->
            if (method.name == "getRemoteConfig") config else throw UnsupportedOperationException(method.name)
        } as RaddStreamApi
    }

    /** One settings instance shared by every collaborator, as production does. */
    private class Fixture(
        config: VipRemoteConfig,
    ) {
        val settings = ServerSettingsRepository(ApplicationProvider.getApplicationContext<Context>())
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        val provider = ConfigProvider(settings, config)
        val repository = CatalogRepository(provider, settings)
        val discovery = DynamicServerDiscovery(settings, ApiProvider(settings))
        val governor = AdCadenceGovernor(FakeDao(), FixedAdWallClock(), FakeInventory(), FakeSwitch())
        val watcher = RemoteConfigWatcher(repository, settings, governor, discovery, scope)

        fun close() = scope.cancel()
    }

    @Test
    fun `a successful poll publishes the body`() = runBlocking {
        val config = VipRemoteConfig(success = true, updatedAt = 123L)
        val fixture = Fixture(config)
        try {
            assertNull(fixture.watcher.lastConfig.value)
            fixture.watcher.refreshNow()
            withTimeout(10_000) {
                while (fixture.watcher.lastConfig.value == null) delay(25)
            }
            assertEquals(config, fixture.watcher.lastConfig.value)
            assertEquals(config, fixture.watcher.lastConfig.first())
        } finally {
            fixture.close()
        }
    }

    @Test
    fun `an unsuccessful poll publishes nothing`() = runBlocking {
        val fixture = Fixture(VipRemoteConfig(success = false))
        try {
            fixture.watcher.refreshNow()
            // The poll completes synchronously on the Unconfined scope:
            // the stub answers without suspending and success=false
            // returns before any publish. If it published, the value
            // would already be set.
            delay(500)
            assertNull(fixture.watcher.lastConfig.value)
        } finally {
            fixture.close()
        }
    }

    @Test
    fun `a degraded body publishes nothing`() = runBlocking {
        val fixture = Fixture(VipRemoteConfig(success = true, settingsUnavailable = true))
        try {
            fixture.watcher.refreshNow()
            delay(500)
            assertNull(fixture.watcher.lastConfig.value)
        } finally {
            fixture.close()
        }
    }

    @Test
    fun `a later good poll replaces the body`() = runBlocking {
        val first = VipRemoteConfig(success = true, updatedAt = 1L)
        val second = VipRemoteConfig(success = true, updatedAt = 2L)
        val fixture = Fixture(first)
        try {
            fixture.watcher.refreshNow()
            withTimeout(10_000) {
                while (fixture.watcher.lastConfig.value == null) delay(25)
            }
            assertEquals(first, fixture.watcher.lastConfig.value)
            // The same watcher, fed a new body, publishes the new one.
            // Retry refreshNow: the first poll may still be finishing
            // its flag saves, and refreshNow coalesces while a refresh
            // is in flight — a single call then would be swallowed.
            fixture.provider.config = second
            withTimeout(10_000) {
                while (fixture.watcher.lastConfig.value != second) {
                    fixture.watcher.refreshNow()
                    delay(100)
                }
            }
            assertEquals(second, fixture.watcher.lastConfig.value)
        } finally {
            fixture.close()
        }
    }
}
