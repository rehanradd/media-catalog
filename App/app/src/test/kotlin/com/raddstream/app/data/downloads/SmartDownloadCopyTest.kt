package com.raddstream.app.data.downloads

import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.IOException
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test

/**
 * Smart downloader (8 Dec 2026): the prefix copy copies exactly [0,
 * prefix) — never the pre-allocated zero tail, never more. Pure I/O
 * with byte-array streams, plain JUnit4 on the JVM.
 */
class SmartDownloadCopyTest {

    private fun bytes(n: Int) = ByteArray(n) { (it % 251).toByte() }

    @Test
    fun `copies exactly the prefix and nothing more`() = runBlocking {
        val input = bytes(1_000)
        val out = ByteArrayOutputStream()
        DownloadService.copyPrefixBytes(ByteArrayInputStream(input), out, 400L)
        assertEquals(400, out.size())
        assertArrayEquals(input.copyOfRange(0, 400), out.toByteArray())
    }

    @Test
    fun `zero prefix copies nothing`() = runBlocking {
        val out = ByteArrayOutputStream()
        DownloadService.copyPrefixBytes(ByteArrayInputStream(bytes(100)), out, 0L)
        assertEquals(0, out.size())
    }

    @Test
    fun `input shorter than the prefix throws`() {
        assertThrows(IOException::class.java) {
            runBlocking {
                DownloadService.copyPrefixBytes(ByteArrayInputStream(bytes(100)), ByteArrayOutputStream(), 400L)
            }
        }
    }
}
