package com.raddstream.app.data

import android.content.Context
import androidx.room.Room
import androidx.test.core.app.ApplicationProvider
import com.raddstream.app.data.local.AppDatabase
import com.raddstream.app.data.local.FavoritePost
import com.raddstream.app.di.appDatabaseOpenHelperFactory
import java.io.File
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * 1-23 (Dec 2026): build 2669 still crashed on EVERY cold start after the
 * first local-file playback — splash, then "Radd keeps stopping" — even
 * after the 1-22 DataStore corruption handler. The diagnosis: the Room
 * file radd_stream_local.db (torn by a force-stop mid-write) read by
 * three unguarded Room Flow collects in HomeViewModel.init. Room has no
 * corruption fallback (fallbackToDestructiveMigration fires only on
 * migration failures, never on corruption), so a corrupt DB threw on
 * open and the app died. These tests pin the durable fix: the production
 * open-helper factory's corruption callback deletes a corrupt DB file so
 * Room recreates an empty database, and the launch-path collects degrade
 * to empty instead of throwing.
 *
 * Why a scratch DB, not the production one: the production database is
 * a Hilt singleton over the shared file, and a test that corrupts the
 * shared file would poison every other test in the CI JVM. Each test
 * here therefore builds its own Room database over its own scratch
 * file, wired with exactly the production open-helper factory
 * ([appDatabaseOpenHelperFactory]) — the factory's corruption callback
 * is what does the deleting, and the builder passes that same value to
 * the database. A test that corrupts the shared database file through
 * the repository would fail for the same reason the 1-22 DataStore test
 * had to be hermetic, so do not reintroduce one.
 */
@RunWith(RobolectricTestRunner::class)
class AppDatabaseCorruptionTest {

    /** A scratch DB file per test — never the production database file. */
    private fun scratchFile(context: Context, name: String): File {
        val file = context.getDatabasePath(name)
        file.parentFile?.mkdirs()
        return file
    }

    /**
     * Overwrite [file] with bytes no SQLite parser can read: 0xFF is not
     * a valid SQLite header ("SQLite format 3\0"), so the open fails on
     * the first byte.
     */
    private fun corrupt(file: File) {
        file.parentFile?.mkdirs()
        file.writeBytes(ByteArray(4096) { 0xFF.toByte() })
    }

    /**
     * A Room database over [file], wired with the production
     * open-helper factory. allowMainThreadQueries is test-only:
     * Robolectric runs the test on the main looper thread, and Room
     * refuses main-thread queries without it.
     */
    private fun dbFor(context: Context, file: File): AppDatabase =
        Room.databaseBuilder(context, AppDatabase::class.java, file.name)
            .openHelperFactory(appDatabaseOpenHelperFactory)
            .fallbackToDestructiveMigration()
            .allowMainThreadQueries()
            .build()

    private fun context(): Context = ApplicationProvider.getApplicationContext()

    @Test
    fun `a corrupt file opens as an empty database`() = runBlocking {
        val file = scratchFile(context(), "corrupt_room_probe_empty.db")
        // Create a real DB first (so there is a real file to corrupt),
        // then close it and overwrite it with garbage.
        val seed = dbFor(context(), file)
        seed.favoriteDao().insert(FavoritePost(id = 1, title = "Seed"))
        seed.close()
        corrupt(file)

        val reopened = dbFor(context(), file)
        // The corrupt file is deleted and recreated empty, not a throw.
        assertTrue(reopened.favoriteDao().getAllFavorites().first().isEmpty())
        reopened.close()
    }

    @Test
    fun `a corrupt file is replaced, so the database keeps answering`() = runBlocking {
        val file = scratchFile(context(), "corrupt_room_probe_usable.db")
        val seed = dbFor(context(), file)
        seed.favoriteDao().insert(FavoritePost(id = 1, title = "Seed"))
        seed.close()
        corrupt(file)

        val reopened = dbFor(context(), file)
        // The corrupt read resets to an empty database, not a throw.
        assertTrue(reopened.favoriteDao().getAllFavorites().first().isEmpty())
        // And the database still takes writes afterwards: the file the
        // callback left is a valid empty database, not a tombstone.
        reopened.favoriteDao().insert(FavoritePost(id = 2, title = "After"))
        assertEquals(
            listOf(2),
            reopened.favoriteDao().getAllFavorites().first().map { it.id },
        )
        reopened.close()
    }

    @Test
    fun `the callback leaves a valid file alone`() = runBlocking {
        val file = scratchFile(context(), "corrupt_room_probe_valid.db")
        val seed = dbFor(context(), file)
        seed.favoriteDao().insert(FavoritePost(id = 7, title = "Kept"))
        seed.close()

        // A fresh open over the same valid file sees the saved row: the
        // callback only fires on corruption, never on a good file.
        val reopened = dbFor(context(), file)
        assertEquals(
            listOf(7),
            reopened.favoriteDao().getAllFavorites().first().map { it.id },
        )
        reopened.close()
    }
}
