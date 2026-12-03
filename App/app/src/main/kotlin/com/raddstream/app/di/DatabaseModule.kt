package com.raddstream.app.di

import android.content.Context
import androidx.room.Room
import androidx.room.RoomDatabase
import androidx.sqlite.db.SupportSQLiteDatabase
import com.raddstream.app.data.cache.ByteRangeManifestDao
import com.raddstream.app.data.cache.CacheFileDao
import com.raddstream.app.data.cache.CacheTaskDao
import com.raddstream.app.data.local.AdCadenceDao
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
 * open and the app died. This callback deletes the corrupt files so the
 * framework's open retry recreates an empty database — a wiped library
 * beats a bricked app. It is the Room-side equivalent of the 1-22
 * DataStore handler.
 *
 * The callback is a top-level internal val (not a private method) so the
 * corruption test can build a scratch DB with exactly the production
 * callback, mirroring ServerSettingsCorruptionTest. The path comes from
 * the database itself, so no Context is needed here.
 */
internal val appDatabaseCorruptionCallback = object : RoomDatabase.Callback() {
    override fun onCorruption(db: SupportSQLiteDatabase) {
        super.onCorruption(db)
        // Delete the corrupt files (main + sidecars) so the open retry
        // recreates an empty database instead of failing again on the
        // same torn file.
        val path = db.path ?: return
        listOf(path, "$path-journal", "$path-wal", "$path-shm").forEach { candidate ->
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
            )
            // The ladder 1 → 7 is continuous, so this fallback never fires for a known schema;
            // it is a last resort against an unknown future version, and no step may ever be
            // planned into it — a destructive migration drops every table, `favorite_posts`
            // included. (Flow-audit #25: the 2 → 3 gap used to make that fallback the plan.)
            .fallbackToDestructiveMigration()
            // 1-23: a corrupt DB file must be deleted and recreated, never
            // brick the app — see appDatabaseCorruptionCallback above.
            // (fallbackToDestructiveMigration never fires for corruption.)
            .addCallback(appDatabaseCorruptionCallback)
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
}

