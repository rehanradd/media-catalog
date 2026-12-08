package com.raddstream.app.di

import com.raddstream.app.data.probe.DeviceTokenStore
import com.raddstream.app.data.ServerSettingsRepository
import com.raddstream.app.data.probe.AndroidProbeEnvironment
import com.raddstream.app.data.probe.ProbeApiGateway
import com.raddstream.app.data.probe.ProbeEngine
import com.raddstream.app.data.probe.ProbeEnvironment
import com.raddstream.app.data.probe.ProbeProber
import com.raddstream.app.data.probe.ProbeSettingsSource
import com.raddstream.app.data.probe.ProbeState
import com.raddstream.app.data.probe.ProbeStore
import com.raddstream.app.data.probe.ProbeTokenSource
import com.raddstream.app.data.probe.RetrofitProbeApiGateway
import dagger.Binds
import dagger.Module
import dagger.hilt.InstallIn
import dagger.hilt.components.SingletonComponent

/**
 * Device-prober bindings (design §1/§2): the coordinator talks to the
 * three probe interfaces, and the implementations are the singletons
 * Hilt already knows how to build. The interfaces exist so the
 * coordinator's batching and back-off are unit-testable with fakes,
 * without DataStore or a server.
 */
@Module
@InstallIn(SingletonComponent::class)
abstract class ProbeModule {

    @Binds
    abstract fun bindProbeState(store: ProbeStore): ProbeState

    @Binds
    abstract fun bindProbeApiGateway(gateway: RetrofitProbeApiGateway): ProbeApiGateway

    @Binds
    abstract fun bindProbeProber(engine: ProbeEngine): ProbeProber

    @Binds
    abstract fun bindProbeEnvironment(environment: AndroidProbeEnvironment): ProbeEnvironment

    @Binds
    abstract fun bindProbeSettingsSource(settings: ServerSettingsRepository): ProbeSettingsSource

    @Binds
    abstract fun bindProbeTokenSource(store: DeviceTokenStore): ProbeTokenSource
}
