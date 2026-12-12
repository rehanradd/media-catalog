package com.raddstream.app.ui.screens

import org.junit.Assert.assertEquals
import org.junit.Test

class SynopsisWordBoundaryTest {
    @Test
    fun `cut backs to word boundary`() {
        assertEquals("hello brave…", wordBoundaryEllipsis("hello brave new world", 14))
        assertEquals("hello…", wordBoundaryEllipsis("hello world", 5))
    }
}
