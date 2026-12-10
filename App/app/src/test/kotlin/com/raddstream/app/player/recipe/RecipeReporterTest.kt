package com.raddstream.app.player.recipe

import com.raddstream.app.network.RaddStreamApi
import com.raddstream.app.network.models.WireRecipe
import com.raddstream.app.network.models.WireRecipeReport
import java.lang.reflect.Proxy
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.Response
import kotlin.coroutines.Continuation
import kotlin.coroutines.intrinsics.COROUTINE_SUSPENDED
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

/**
 * Hybrid recipe engine — failure/play reports (spec §3). Ids and error classes only: a report
 * can never leak a raw URL, header, or token. Fire-and-forget: a dead report call never
 * becomes a viewer-facing error, and a missing device id skips reporting instead of
 * inventing one.
 *
 * `runTest` + `advanceUntilIdle`: the reporter launches on the test scope, so the test waits
 * for the fire-and-forget launch to land before asserting — a plain `runBlocking` would
 * assert before the launch runs.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class RecipeReporterTest {

    private fun recipe() = WireRecipe(recipeId = "r-1", recipeVersion = 1, band = "1080p")

    private fun plan() = RecipePlan(
        recipes = listOf(recipe()),
        releaseId = 555L,
        band = "1080p",
        reportEndpoint = "/api/v2/recipe/report",
    )

    /** A proxy API that records reportRecipe calls and answers 200 — the pattern the download
     * ledger tests use for the same interface. */
    private class CapturingApi(
        val captured: MutableList<Pair<String, WireRecipeReport>>,
        var fail: Boolean = false,
    ) {
        val api: RaddStreamApi = Proxy.newProxyInstance(
            javaClass.classLoader,
            arrayOf(RaddStreamApi::class.java),
        ) { _, method, args ->
            val continuation = args!!.last() as Continuation<Any?>
            when (method.name) {
                "reportRecipe" -> {
                    captured += (args[0] as String) to (args[1] as WireRecipeReport)
                    if (fail) continuation.resumeWithException(RuntimeException("boom"))
                    else continuation.resume(Response.success(Unit))
                }
                else -> continuation.resumeWithException(
                    UnsupportedOperationException("unused in this test: ${method.name}"),
                )
            }
            COROUTINE_SUSPENDED
        } as RaddStreamApi
    }

    @Test
    fun `a failed report posts the endpoint, the ids and the error class`() = runTest {
        val capturing = CapturingApi(ArrayList())
        val reporter = RecipeReporter(capturing.api, this, "d_0123456789abcdef", "3381")
        reporter.reportFailed(
            plan(), recipe(),
            RecipeFailure(RecipeErrorClass.HTTP_STATUS, failedStep = 1, httpStatus = 403),
            elapsedMs = 812L,
        )
        advanceUntilIdle()
        assertEquals(1, capturing.captured.size)
        val (url, body) = capturing.captured[0]
        assertEquals("/api/v2/recipe/report", url)
        assertEquals("d_0123456789abcdef", body.deviceId)
        assertEquals("3381", body.appVersion)
        assertEquals("r-1", body.recipeId)
        assertEquals(555L, body.releaseId)
        assertEquals("1080p", body.band)
        assertEquals("failed", body.outcome)
        assertEquals("http_status", body.errorClass)
        assertEquals(1, body.failedStep)
        assertEquals(403, body.httpStatus)
        assertEquals(812L, body.elapsedMs)
        assertTrue(body.attemptedAt > 0)
    }

    @Test
    fun `a played report marks minted ok and a stale report marks it not`() = runTest {
        val capturing = CapturingApi(ArrayList())
        val reporter = RecipeReporter(capturing.api, this, "d_abc", "3381")
        reporter.reportPlayed(plan(), recipe())
        reporter.reportStale(plan(), recipe())
        advanceUntilIdle()
        assertEquals(listOf("played", "stale"), capturing.captured.map { it.second.outcome })
        assertTrue(capturing.captured[0].second.mintedOk)
        assertTrue(!capturing.captured[1].second.mintedOk)
    }

    @Test
    fun `no device id sends nothing`() = runTest {
        val capturing = CapturingApi(ArrayList())
        val reporter = RecipeReporter(capturing.api, this, null, "3381")
        reporter.reportFailed(
            plan(), recipe(),
            RecipeFailure(RecipeErrorClass.NETWORK),
            elapsedMs = 10L,
        )
        advanceUntilIdle()
        assertTrue(capturing.captured.isEmpty())
    }

    @Test
    fun `a failing report call never throws`() = runTest {
        val capturing = CapturingApi(ArrayList(), fail = true)
        val reporter = RecipeReporter(capturing.api, this, "d_abc", "3381")
        // Must return normally: the server's demotion is best-effort, and a dead report
        // must never become a viewer-facing error.
        reporter.reportFailed(
            plan(), recipe(),
            RecipeFailure(RecipeErrorClass.TIMEOUT),
            elapsedMs = 10L,
        )
        advanceUntilIdle()
        assertEquals(1, capturing.captured.size)
    }
}
