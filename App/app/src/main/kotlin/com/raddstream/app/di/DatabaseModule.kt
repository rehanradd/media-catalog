package com.raddstream.app.di

import android.content.Context
import androidx.room.Room
import androidx.sqlite.db.SupportSQLiteDatabase
import androidx.sqlite.db.SupportSQLiteOpenHelper
import androidx.sqlite.db.framework.FrameworkSQLiteOpenHelperFactory
import com.raddstream.app.data.cache.ByteRangeManifestDao
import com.raddstream.app.data.cache.CacheFileDao
import com.raddstream.app.data.cache.CacheTaskDao
import com.raddstream.app.data.local.AdCadenceDao
import com.raddstream.app.data.local.ApiResponseCacheDao
import com.raddstream.app.data.local.AppDatabase
import com.raddstream.app.data.local.CatalogFtsDao
import com.raddstream.app.data.local.DownloadsForYouDao
import com.raddstream.app.data.local.FavoriteDao
import com.raddstream.app.data.local.FollowedSeriesDao
import com.raddstream.app.data.local.LiveTvFavouriteDao
import com.raddstream.app.data.local.SyncedProgressDao
import com.raddstream.app.data.local.TitleFeedbackDao
import com.raddstream.app.data.local.TitleSyncPrefsDao
import com.raddstream.app.data.local.UnavailableWorkDao
import com.raddstream.app.data.local.WatchHistoryDao
import dagger.Module
import dagger.Provides
import dagger.hilt.InstallIn
import dagger.hilt.android.qualifiers.ApplicationContext
import dagger.hilt.components.SingletonComponent
import java.io.File
import javax.inject.Singleton

/**
 * 1-23 (Dec 2026): build 2669 still crashed on EVERY cold start after the
 * first local-file playback — splash, then "Radd keeps stopping" — even
 * after the 1-22 DataStore corruption handler. The diagnosis: the Room
 * file radd_stream_local.db (torn by a force-stop mid-write) read by
 * three unguarded Room Flow collects in HomeViewModel.init. Room has no
 * corruption fallback (fallbackToDestructiveMigration fires only on
 * migration failures, never on corruption), so a corrupt DB threw on
 * open and the app died. This factory deletes the corrupt files so the
 * framework's open retry recreates an empty database — a wiped library
 * beats a bricked app. It is the Room-side equivalent of the 1-22
 * DataStore handler.
 *
 * Why a factory, not a RoomDatabase.Callback: onCorruption does NOT
 * exist on RoomDatabase.Callback (Room 2.7.2) — it lives on
 * SupportSQLiteOpenHelper.Callback (androidx.sqlite.db), which Room
 * only reaches through the SupportSQLiteOpenHelper.Factory. The first
 * 1-23 attempt put the override on RoomDatabase.Callback and CI
 * refused it ("onCorruption overrides nothing"). So this factory wraps
 * Room's own callback (RoomOpenHelper — the one that runs migrations
 * and the identity-hash check) in a delegating callback that overrides
 * ONLY onCorruption, and hands the wrapped configuration to
 * FrameworkSQLiteOpenHelperFactory, the default factory Room would
 * have used. Every other lifecycle event (onCreate / onUpgrade /
 * onDowngrade / onConfigure / onOpen) is delegated untouched, so
 * migrations and schema creation behave exactly as before.
 * (API verified against the androidx.sqlite reference + AOSP source:
 * SupportSQLiteOpenHelper.Callback(version), open
 * onCorruption(db: SupportSQLiteDatabase); Factory.create(Configuration);
 * Configuration.builder(context).name().callback().noBackupDirectory().
 * allowDataLossOnRecovery().build(); RoomDatabase.Builder
 * .openHelperFactory(factory).)
 *
 * The factory is a top-level internal val (not a private method) so the
 * corruption test can build a scratch DB with exactly the production
 * factory, mirroring ServerSettingsCorruptionTest. The path comes from
 * the database itself, so no Context is needed here.
 */
internal val appDatabaseOpenHelperFactory: SupportSQLiteOpenHelper.Factory =
    object : SupportSQLiteOpenHelper.Factory {
        private val delegate = FrameworkSQLiteOpenHelperFactory()

        override fun create(
            configuration: SupportSQLiteOpenHelper.Configuration,
        ): SupportSQLiteOpenHelper {
            val wrapped = SupportSQLiteOpenHelper.Configuration.builder(configuration.context)
                .name(configuration.name)
                .callback(CorruptionDeletingCallback(configuration.callback))
                .noBackupDirectory(configuration.useNoBackupDirectory)
                .allowDataLossOnRecovery(configuration.allowDataLossOnRecovery)
                .build()
            return delegate.create(wrapped)
        }
    }

/**
 * Wraps Room's own SupportSQLiteOpenHelper.Callback (RoomOpenHelper)
 * and adds corruption recovery: on corruption, delete the corrupt
 * files so the framework's open retry recreates an empty database.
 * Every other lifecycle event is delegated verbatim — this class must
 * never decide schema or migration behavior, only delete on
 * corruption.
 */
private class CorruptionDeletingCallback(
    private val delegate: SupportSQLiteOpenHelper.Callback,
) : SupportSQLiteOpenHelper.Callback(delegate.version) {

    override fun onConfigure(db: SupportSQLiteDatabase) = delegate.onConfigure(db)

    override fun onCreate(db: SupportSQLiteDatabase) = delegate.onCreate(db)

    override fun onUpgrade(db: SupportSQLiteDatabase, oldVersion: Int, newVersion: Int) =
        delegate.onUpgrade(db, oldVersion, newVersion)

    override fun onDowngrade(db: SupportSQLiteDatabase, oldVersion: Int, newVersion: Int) =
        delegate.onDowngrade(db, oldVersion, newVersion)

    override fun onOpen(db: SupportSQLiteDatabase) = delegate.onOpen(db)

    override fun onCorruption(db: SupportSQLiteDatabase) {
        // Default behavior: delete the corrupt database file (and its
        // sidecars, via SQLiteDatabase.deleteDatabase).
        super.onCorruption(db)
        // Belt-and-braces: drop any rollback-journal / WAL sidecars
        // that survive, so the open retry cannot trip over them.
        val path = db.path ?: return
        listOf("$path-journal", "$path-wal", "$path-shm").forEach { candidate ->
            runCatching { File(candidate).delete() }
        }
    }
}

@Module
@InstallIn(SingletonComponent::class)
object DatabaseModule {

    @Provides
    @Singleton
    fun provideAppDatabase(@ApplicationContext context: Context): AppDatabase {
        return Room.databaseBuilder(
            context,
            AppDatabase::class.java,
            "radd_stream_local.db",
        )
            .addMigrations(
                AppDatabase.MIGRATION_1_2,
                AppDatabase.MIGRATION_2_3,
                AppDatabase.MIGRATION_3_4,
                AppDatabase.MIGRATION_4_5,
                AppDatabase.MIGRATION_5_6,
                AppDatabase.MIGRATION_6_7,
                AppDatabase.MIGRATION_7_8,
                AppDatabase.MIGRATION_8_9,
                AppDatabase.MIGRATION_9_10,
                AppDatabase.MIGRATION_10_11,
                AppDatabase.MIGRATION_11_12,
                AppDatabase.MIGRATION_12_13,
                AppDatabase.MIGRATION_13_14,
                AppDatabase.MIGRATION_14_15,
                AppDatabase.MIGRATION_15_16,
            )
            // The ladder 1 → 7 is continuous, so this fallback never fires for a known schema;
            // it is a last resort against an unknown future version, and no step may ever be
            // planned into it — a destructive migration drops every table, `favorite_posts`
            // included. (Flow-audit #25: the 2 → 3 gap used to make that fallback the plan.)
            .fallbackToDestructiveMigration()
            // 1-23: a corrupt DB file must be deleted and recreated, never
            // brick the app — see appDatabaseOpenHelperFactory above.
            // (fallbackToDestructiveMigration never fires for corruption.)
            .openHelperFactory(appDatabaseOpenHelperFactory)
            .build()
    }

    @Provides
    fun provideFavoriteDao(database: AppDatabase): FavoriteDao {
        return database.favoriteDao()
    }

    @Provides
    fun provideCacheTaskDao(database: AppDatabase): CacheTaskDao {
        return database.cacheTaskDao()
    }

    @Provides
    fun provideCacheFileDao(database: AppDatabase): CacheFileDao {
        return database.cacheFileDao()
    }

    @Provides
    fun provideByteRangeManifestDao(database: AppDatabase): ByteRangeManifestDao {
        return database.byteRangeManifestDao()
    }

    @Provides
    fun provideSyncedProgressDao(database: AppDatabase): SyncedProgressDao {
        return database.syncedProgressDao()
    }

    @Provides
    fun provideWatchHistoryDao(database: AppDatabase): WatchHistoryDao {
        return database.watchHistoryDao()
    }

    @Provides
    fun provideAdCadenceDao(database: AppDatabase): AdCadenceDao {
        return database.adCadenceDao()
    }

    @Provides
    fun provideUnavailableWorkDao(database: AppDatabase): UnavailableWorkDao {
        return database.unavailableWorkDao()
    }

    @Provides
    fun provideLiveTvFavouriteDao(database: AppDatabase): LiveTvFavouriteDao {
        return database.liveTvFavouriteDao()
    }

    @Provides
    fun provideFollowedSeriesDao(database: AppDatabase): FollowedSeriesDao {
        return database.followedSeriesDao()
    }

    @Provides
    fun provideCatalogFtsDao(database: AppDatabase): CatalogFtsDao {
        return database.catalogFtsDao()
    }

    @Provides
    fun provideTitleFeedbackDao(database: AppDatabase): TitleFeedbackDao {
        return database.titleFeedbackDao()
    }

    @Provides
    fun provideTitleSyncPrefsDao(database: AppDatabase): TitleSyncPrefsDao {
        return database.titleSyncPrefsDao()
    }

    @Provides
    fun provideDownloadsForYouDao(database: AppDatabase): DownloadsForYouDao {
        return database.downloadsForYouDao()
    }

    @Provides
    fun provideApiResponseCacheDao(database: AppDatabase): ApiResponseCacheDao {
        return database.apiResponseCacheDao()
    }
}

