package com.raddstream.app.viewmodel

import java.io.File
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Build 2829 re-proof, Test 4 (Revyl Pixel 7, session 62b3feee): playback was
 * paused at a verified 2:00 / 1:50:03, the app was force-stopped and relaunched,
 * and Play offered "Resume from 4:30?" — the saved position was 4:30, not the
 * recorded 2:00 pause point. The position write lagged the displayed pause
 * point.
 *
 * The code proved the lag, not a regression: no position-path code changed
 * between 2820 (paused at 2:15, offered 2:15) and 2829. The durable local
 * store was written ONLY on pause / sheet / end / teardown, through a
 * fire-and-forget `viewModelScope.launch` — never while playing, and with no
 * guarantee the edit landed before the ViewModel was cleared or the process
 * died. And "Start over" cleared only the in-memory map, so a stale durable
 * value resurfaced on the next seed.
 *
 * The ViewModel's twelve injected deps have no fakes anywhere in the repo and
 * its controller binds a real service, so no JVM test can pause a title and
 * kill the process for real. What a JVM test CAN pin is the wiring the fix
 * depends on: the ticker banks a local position while it plays, the pause
 * write cannot be cancelled, the duration is read before the launch, and
 * "Start over" clears the durable store. If any of those lines moves or is
 * deleted, this test goes red — that is the regression gate. End-to-end
 * pause → kill → relaunch still needs a device run; this test is the guard
 * that the fix stays in the code.
 */
class PlayerLocalResumeTest {

    @Test
    fun `the ticker banks a local file's position while it plays`() {
        val source = File(VM_PATH).readText()
        val reportAt = source.indexOf("reportResume(c, c.currentPosition, forced = false)")
        val bankAt = source.indexOf("rememberLocalPosition(c, c.currentPosition, forced = false)")
        assertTrue("the ticker must report the playhead while playing", reportAt >= 0)
        assertTrue(
            "the ticker must also bank a local file's position while it plays — " +
                "reportResume returns early for local files (no sync scope), so " +
                "without this the store is only written on pause",
            bankAt > reportAt && bankAt - reportAt < 600,
        )
    }

    @Test
    fun `a pause write cannot be cancelled by leaving the player`() {
        val body = rememberResumeBody()
        assertTrue(
            "rememberResume must launch the local save NonCancellable — a Back " +
                "press right after pausing clears the ViewModel and cancels a " +
                "plain launch, and the store keeps the previous (later) value",
            body.contains("viewModelScope.launch(NonCancellable)") &&
                body.contains("localResumeRepository.savePosition(key, pos, duration)"),
        )
    }

    @Test
    fun `the pause write reads the duration before launching`() {
        val body = rememberResumeBody()
        val durationAt = body.indexOf("val duration = c.duration")
        val launchAt = body.indexOf("viewModelScope.launch")
        assertTrue("rememberResume must capture the duration before launching", durationAt >= 0)
        assertTrue(
            "the duration must be read before the launch — reading it inside " +
                "the lambda lets a controller reset turn the save into a silent " +
                "no-op (duration <= 0 returns without writing)",
            durationAt < launchAt,
        )
    }

    @Test
    fun `starting over clears the durable local store`() {
        val body = resolveResumeBody()
        val mapAt = body.indexOf("resumeByTarget.remove(key)")
        val storeAt = body.indexOf("localResumeRepository.removePosition(key)")
        assertTrue("Start over must clear the in-memory map", mapAt >= 0)
        assertTrue(
            "Start over must also clear the durable store — the seed reads " +
                "the store, not the map, so leaving the entry means the next " +
                "Play offers the old position again",
            storeAt > mapAt,
        )
    }

    // Defect C (8 Dec 2026): the Room side of "Start over". A server
    // title's resume is seeded from the durable stores — the Room
    // synced_progress row, the Room watch_history row, and the server
    // progress — not from the in-memory map, so clearing the map alone
    // left the next Detail open offering "Resume" at the old position.

    @Test
    fun `starting over clears the server title's durable stores`() {
        val body = resolveResumeBody()
        val mapAt = body.indexOf("resumeByTarget.remove(key)")
        val serverAt = body.indexOf("syncAccountRepository.removeProgress(")
        val historyAt = body.indexOf("watchHistoryDao.remove(")
        val syncedAt = body.indexOf("syncedProgressDao.remove(")
        assertTrue("Start over must clear the in-memory map", mapAt >= 0)
        assertTrue(
            "Start over must also clear the server progress — the seed " +
                "reads it, not the map, so leaving it means the next " +
                "Detail open offers Resume at the old position",
            serverAt > mapAt,
        )
        assertTrue(
            "Start over must also clear the Room watch_history row",
            historyAt > mapAt,
        )
        assertTrue(
            "Start over must also clear the Room synced_progress row",
            syncedAt > mapAt,
        )
    }

    @Test
    fun `the tick write rides the 15 s gate`() {
        val body = rememberLocalPositionBody()
        assertTrue(
            "the tick write must ride the 15 s gate — the ticker calls it five " +
                "times a second, so an ungated write would hammer the DataStore",
            body.contains("HISTORY_WRITE_INTERVAL_MS") &&
                body.contains("lastLocalResumeWriteAt"),
        )
    }

    @Test
    fun `the tick write never fires for a stream`() {
        val body = rememberLocalPositionBody()
        assertTrue(
            "the tick write must return early unless the key is a device " +
                "address — streams bank through Room, not the local store",
            body.contains("if (!isLocalResumeUri(key)) return"),
        )
    }

    /** The order check needs its own guard: prove it sees a reversed body as broken. */
    @Test
    fun `the order check refuses a duration read after the launch`() {
        val reversed = "private fun rememberResume() {\n" +
            "    viewModelScope.launch { localResumeRepository.savePosition(key, pos, c.duration) }\n" +
            "    val duration = c.duration\n" +
            "}"
        assertTrue(
            "a body that launches before reading the duration must fail the " +
                "order the real body passes",
            reversed.indexOf("val duration = c.duration") > reversed.indexOf("viewModelScope.launch"),
        )
        val real = rememberResumeBody()
        assertTrue(
            "and the real body must pass that same order",
            real.indexOf("val duration = c.duration") < real.indexOf("viewModelScope.launch"),
        )
    }

    /**
     * The `rememberResume` body, sliced between its own markers — a whole-file
     * `contains` would be satisfied by a launch anywhere else in the file, and
     * a launch in the wrong function is the regression this test exists to catch.
     */
    private fun rememberResumeBody(): String {
        val source = File(VM_PATH).readText()
        val start = source.indexOf("private fun rememberResume(")
        assertTrue("rememberResume must exist in $VM_PATH", start >= 0)
        val end = source.indexOf("reportResume(c, pos, forced)", startIndex = start)
        assertTrue("rememberResume must call reportResume", end > start)
        return source.substring(start, end)
    }

    private fun rememberLocalPositionBody(): String {
        val source = File(VM_PATH).readText()
        val start = source.indexOf("private fun rememberLocalPosition(")
        assertTrue("rememberLocalPosition must exist in $VM_PATH", start >= 0)
        val end = source.indexOf("private var lastLocalResumeWriteAt", startIndex = start)
        assertTrue("rememberLocalPosition must be followed by its write clock", end > start)
        return source.substring(start, end)
    }

    private fun resolveResumeBody(): String {
        val source = File(VM_PATH).readText()
        val start = source.indexOf("fun resolveResume(resume: Boolean)")
        assertTrue("resolveResume must exist in $VM_PATH", start >= 0)
        val end = source.indexOf("fun playFrom(", startIndex = start)
        assertTrue("resolveResume must be followed by playFrom", end > start)
        return source.substring(start, end)
    }

    private companion object {
        const val VM_PATH = "src/main/kotlin/com/raddstream/app/viewmodel/PlayerViewModel.kt"
    }
}
