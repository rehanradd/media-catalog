package com.raddstream.app.viewmodel

import com.raddstream.app.network.models.Codec
import com.raddstream.app.network.models.CoverageType
import com.raddstream.app.network.models.EpisodeGuideEntry
import com.raddstream.app.network.models.HdrFormat
import com.raddstream.app.network.models.LinkState
import com.raddstream.app.network.models.ReleaseDetail
import com.raddstream.app.network.models.ReleaseLabelParsing
import com.raddstream.app.network.models.Resolution
import com.raddstream.app.network.models.SeasonArtwork
import com.raddstream.app.network.models.SourceDetail
import com.raddstream.app.network.models.SourceTag
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Pins the SURVIVING presentation layer: `RankedPrint` fields read off the surviving
 * [com.raddstream.app.network.models.PrintDescriptor], the ranking (a CAM can never beat an
 * official print; rank = the print's own score on the 0..1000 print scale), the season/episode
 * grouping, the link health, and the capability chips.
 *
 * This test REPLACES the deleted `ReleaseParserTest`, so it also pins the behaviour that file
 * covered — the ranking, the season grouping, the size parsing, the language detection, the
 * hdr detection, the link health, and the capability chips — now asserted against the surviving
 * model so the collapse is provably behaviour-preserving (except the two documented deltas:
 * binary size units, and no fabricated resolution from a bare quality word).
 *
 * The tests feed the v1 free-TEXT columns (`release_title`, `quality`, `codec`, `size`,
 * `season`, `episode`, `languages`) exactly as `GET /api/v1/posts/{id}` serves them; every
 * structured field is derived by [ReleaseLabelParsing], never handed in.
 */
class ReleaseLayoutBuilderTest {

    /** One v1 release row: `ReleaseLayoutBuilder` reads every print field off its descriptor. */
    private fun release(
        id: Int,
        releaseTitle: String? = null,
        quality: String? = null,
        codec: String? = null,
        size: String? = null,
        season: String? = null,
        episode: String? = null,
        languages: String? = null,
        sources: List<SourceDetail> = emptyList(),
    ) = ReleaseDetail(
        id = id,
        releaseTitle = releaseTitle,
        quality = quality,
        codec = codec,
        size = size,
        season = season,
        episode = episode,
        languages = languages,
        sources = sources,
    )

    /** One link, built the way the v1 link view answers — classify() derives the rest. */
    private fun source(
        linkId: Int,
        status: String? = "active",
        kind: String = "direct",
        playability: String = "stream",
        ephemeral: Boolean = false,
        resumable: Boolean = true,
    ): SourceDetail = SourceDetail(
        streamId = "stream-$linkId",
        linkId = linkId,
        playUrl = "https://redirector.invalid/stream?id=stream-$linkId",
        label = "Fast direct",
        kind = kind,
        playability = playability,
        status = status,
        isTemporary = if (ephemeral) true else null,
        isResumable = if (resumable) true else null,
    )

    /** Movie prints land in [com.raddstream.app.viewmodel.ReleaseLayout.workPrints]. */
    private fun moviePrint(vararg releases: ReleaseDetail) =
        ReleaseLayoutBuilder.build(contentType = "movie", releases = releases.toList()).workPrints

    @Test
    fun `official prints rank above cam regardless of resolution`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "movie",
            releases = listOf(
                release(id = 1, releaseTitle = "Movie 2160p CAM Telecine", quality = "2160p"),
                release(id = 2, releaseTitle = "Movie 1080p WEB-DL", quality = "1080p"),
            ),
        )
        val best = layout.workPrints.first()
        assertEquals(2, best.releaseId)
        assertFalse(best.isCam)
        // The print axis IS the surviving 0..1000 quality_score — a CAM is capped below any
        // official print there, and comparing it with the official print's own score is the
        // single ranking surface now (the deleted parser's tier-sum rankKey is gone).
        assertTrue(best.qualityScore > layout.workPrints.last().qualityScore)
        assertTrue(layout.workPrints.last().isCam)
        assertFalse(layout.isSeriesLike)
    }

    @Test
    fun `cam detection from telecine and hdts tokens`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "movie",
            releases = listOf(
                release(id = 1, releaseTitle = "Movie 720p HDTS", quality = "720p"),
                release(id = 2, releaseTitle = "Movie 720p WEBRip", quality = "720p"),
            ),
        )
        val cam = layout.workPrints.first { it.isCam }
        assertEquals(1, cam.releaseId)
        assertEquals(1, layout.camPrintCount)
        assertEquals(1, layout.officialPrintCount)
    }

    @Test
    fun `a 4k cam still cannot outrank an official sd print`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "movie",
            releases = listOf(
                release(id = 1, releaseTitle = "Big 2160p Telecine", quality = "2160p"),
                release(id = 2, releaseTitle = "Big 480p WEBRip", quality = "480p"),
            ),
        )
        val best = layout.workPrints.first()
        assertEquals(2, best.releaseId)
        assertFalse(best.isCam)
        assertEquals(Resolution.R480, best.resolution)
        assertTrue(layout.workPrints.first { it.releaseId == 1 }.isCam)
    }

    @Test
    fun `seasons come out newest first and absolute numbers stay chronological`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "tv",
            releases = listOf(
                release(id = 1, releaseTitle = "Alpha S01 E01", season = "1", episode = "1"),
                release(id = 2, releaseTitle = "Alpha S01 E02", season = "1", episode = "2"),
                release(id = 3, releaseTitle = "Alpha S02 E01", season = "2", episode = "1"),
            ),
        )
        // Session 114: the viewer lands on the latest season, not the first
        // one ever made — S02 first, S01 last.
        assertEquals(listOf(2, 1), layout.seasons.map { it.number })
        // The flip is display-only: absolute numbering still runs
        // chronologically, S01E01 first.
        val s1 = layout.seasons.first { it.number == 1 }
        assertEquals(1, s1.episodes.first().absoluteNumber)
        assertEquals(2, s1.episodes.last().absoluteNumber)
        assertEquals(3, layout.seasons.first { it.number == 2 }.episodes.first().absoluteNumber)
        // Episodes inside a season stay oldest-first.
        assertEquals(listOf(1, 2), s1.episodes.map { it.numberWithinSeason })
    }

    @Test
    fun `series prints group into seasons and episodes`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "tv",
            releases = listOf(
                release(id = 1, releaseTitle = "Alpha S01 E01", season = "1", episode = "1"),
                release(id = 2, releaseTitle = "Alpha S01 E02", season = "1", episode = "2"),
                release(id = 3, releaseTitle = "Alpha S02 E01", season = "2", episode = "1"),
            ),
        )
        assertTrue(layout.isSeriesLike)
        assertEquals(2, layout.seasons.size)
        val s1 = layout.seasons.first { it.number == 1 }
        assertEquals(2, s1.episodes.size)
        assertEquals(1, s1.episodes.first().numberWithinSeason)
        assertEquals(3, layout.seasons.first { it.number == 2 }.episodes.first().absoluteNumber)
        assertTrue(layout.workPrints.isEmpty())
        assertEquals(3, layout.totalPrints)
    }

    @Test
    fun `a bare episode column range becomes the print's range not its first episode`() {
        // Screenshot pass 2, issue 8 (30 Nov 2026): the wire sends
        // episode="5-20" for a range print and the label names no
        // range — the column must feed range detection, or the print
        // collapses to a single episode.
        val descriptor = ReleaseLabelParsing.describe(
            releaseTitle = "Alpha 1080p",
            season = "1",
            episode = "5-20",
        )
        assertEquals("5-20", descriptor.episodeRange)
        assertEquals(0, descriptor.episode)
        assertEquals(CoverageType.EPISODE_RANGE, descriptor.coverageType)
        assertEquals(16, descriptor.episodeCountCovered)
        // And a bare single episode still parses as one episode.
        val single = ReleaseLabelParsing.describe(
            releaseTitle = "Alpha 1080p",
            season = "1",
            episode = "5",
        )
        assertEquals("", single.episodeRange)
        assertEquals(5, single.episode)
        assertEquals(CoverageType.SINGLE_EPISODE, single.coverageType)
    }

    @Test
    fun `a range print from the episode column expands to every episode it covers`() {
        // Screenshot pass 2, issue 8 (30 Nov 2026): the pass's list
        // showed Ep 1 then Ep 4 because each range print collapsed to
        // its first episode. Every covered episode becomes a row now,
        // and the range print covers each of its rows, not just the first.
        val layout = ReleaseLayoutBuilder.build(
            contentType = "tv",
            releases = listOf(
                release(id = 1, releaseTitle = "Alpha 1080p", season = "1", episode = "5-20"),
                release(id = 2, releaseTitle = "Alpha 1080p", season = "1", episode = "1"),
            ),
        )
        assertTrue(layout.isSeriesLike)
        val s1 = layout.seasons.first { it.number == 1 }
        // The range print covers 5..20 and the single print covers 1;
        // episodes 2..4 have no print, so the builder (which builds
        // episode rows only from prints' episodeFrom..episodeTo) has no
        // row for them. listOf(1) + (5..20) is every episode a print covers —
        // (1..20) was the test's error, not the builder's: it demanded
        // rows for episodes no print covers.
        assertEquals(listOf(1) + (5..20), s1.episodes.map { it.numberWithinSeason })
        val ep20 = s1.episodes.first { it.numberWithinSeason == 20 }
        assertTrue(ep20.prints.any { it.releaseId == 1 })
    }

    @Test
    fun `season pack prints land in packedSeasons not seasons`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "tv",
            releases = listOf(
                release(id = 1, releaseTitle = "Bob S01 Netflix Pack", season = "1"),
                release(id = 2, releaseTitle = "Bob S01 E01", season = "1", episode = "1"),
            ),
        )
        assertEquals(1, layout.seasons.size)
        val s1 = layout.seasons.first()
        assertEquals(1, s1.episodes.size)
        assertEquals(1, s1.packedPrints.size)
        assertEquals(listOf(1), layout.packedSeasons)
    }

    @Test
    fun `season pack with no per-episode rows stays honest and unparsed`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "tv",
            releases = listOf(
                release(id = 1, releaseTitle = "Keanu Reeves Bombee Season Pack", season = "1"),
            ),
        )
        val season = layout.seasons.first()
        assertEquals(1, season.packedPrints.size)
        // We must NOT invent an episode count we don't have.
        assertTrue(season.episodes.isEmpty())
        assertEquals(0, season.episodeCount)
    }

    @Test
    fun `scope columns drive coverage and the season list stays populated`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "series",
            releases = listOf(
                release(id = 1, releaseTitle = "Alice Season 1 Complete", season = "1"),
                release(id = 2, releaseTitle = "Alice S02 Ep 3-7", season = "2"),
                release(id = 3, releaseTitle = "Alice S02", season = "2", episode = "4"),
            ),
        )
        fun find(id: Int) = (layout.seasons.flatMap { it.packedPrints + it.episodes.flatMap { e -> e.prints } } +
            layout.workPrints).first { it.releaseId == id }
        val packed = find(1)
        assertEquals(CoverageType.SEASON_PACK, packed.coverage)
        assertTrue(packed.isPacked)
        assertEquals(1, packed.season)
        val range = find(2)
        assertEquals(CoverageType.EPISODE_RANGE, range.coverage)
        assertEquals(2, range.season)
        val ep = find(3)
        assertEquals(CoverageType.SINGLE_EPISODE, ep.coverage)
        assertEquals(4, ep.episodeFrom)
        assertEquals(4, ep.episodeTo)
        assertEquals(listOf(1), layout.packedSeasons)
    }

    @Test
    fun `link health maps status and ephemerality`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "movie",
            releases = listOf(
                release(
                    id = 1, releaseTitle = "Movie 1080p", quality = "1080p",
                    sources = listOf(
                        source(linkId = 10, status = "dead", kind = "resolve", playability = "stream"),
                        source(linkId = 11, status = "active", kind = "direct", playability = "stream"),
                    ),
                ),
                release(
                    id = 2, releaseTitle = "Movie 720p", quality = "720p",
                    sources = listOf(
                        source(linkId = 12, status = "active", kind = "direct", playability = "stream", ephemeral = true),
                        source(linkId = 13, status = "active", kind = "download", playability = "download"),
                    ),
                ),
            ),
        )
        val print = layout.workPrints.first { it.releaseId == 1 }
        assertEquals(1, print.availableLinks) // dead link excluded
        val active = print.links.first { it.linkId == 11 }
        assertEquals(LinkState.ACTIVE, active.health)
        assertTrue(active.resumable)
        assertFalse(active.ephemeral)
        assertTrue(active.playableHere)
        // The download link counts as available (not dead) but is NOT playable here.
        val playable = layout.workPrints.first { it.releaseId == 2 }
        assertEquals(2, playable.availableLinks)
        assertTrue(playable.playableHere)
        assertFalse(playable.links.first { it.linkId == 13 }.playableHere)
        assertTrue(playable.links.first { it.linkId == 12 }.ephemeral)
    }

    @Test
    fun `an unseen status word degrades to UNKNOWN instead of a guess`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "movie",
            releases = listOf(
                release(
                    id = 1, releaseTitle = "Movie 1080p", quality = "1080p",
                    sources = listOf(source(linkId = 90, status = "smouldering")),
                ),
                release(
                    id = 2, releaseTitle = "Movie 720p", quality = "720p",
                    sources = listOf(source(linkId = 91, status = "expired", kind = "download", playability = "download")),
                ),
            ),
        )
        val print = layout.workPrints.first { it.releaseId == 1 }
        // "smouldering" is not in the grammar — never silently "active".
        assertEquals(LinkState.UNKNOWN, print.links.first().health)
        assertEquals(1, print.availableLinks) // UNKNOWN is not DEAD
        // ...and an UNKNOWN-status link is still presentable by our one player: health != DEAD.
        assertTrue(print.playableHere)
        // `expired` degrades honestly too, and an EXPIRED link is not available.
        val expired = layout.workPrints.first { it.releaseId == 2 }
        assertEquals(LinkState.EXPIRED, expired.links.first().health)
        assertTrue(expired.links.first().health.isDead)
        assertEquals(0, expired.availableLinks)
    }

    @Test
    fun `size comes from the surviving grammar in binary units`() {
        // v1 serves size as TEXT; `ReleaseLabelParsing.detectSize` parses it BINARY (1024), the
        // server-faithful rule. `parseSizeBytes` is gone with the deleted parser.
        val print = moviePrint(release(id = 1, releaseTitle = "Film", size = "2.4GB")).first()
        assertEquals(2_576_980_378L, print.sizeBytes)
        assertNull(moviePrint(release(id = 2, releaseTitle = "Film", size = "unknown")).first().sizeBytes)
    }

    @Test
    fun `the size a print shows matches the size the print carries`() {
        // sizeBytes is BINARY, so the formatter that shows it must divide by 1024 too.
        // Dividing by 1000 printed the same file two ways: the release row's own "2.4 GB"
        // and a detail line claiming "2.6 GB" — and the download card, which reads sizeBytes
        // directly, agreed with neither.
        val print = moviePrint(release(id = 1, releaseTitle = "Film", size = "2.4GB")).first()
        assertTrue(
            "detailLine read \"${print.detailLine}\" for a 2.4GB print",
            print.detailLine.contains("2.4 GB"),
        )
    }

    @Test
    fun `languages come from the surviving grammar`() {
        val print = moviePrint(release(id = 1, releaseTitle = "Film", languages = "Hindi English Dual Audio")).first()
        assertTrue(print.languages.contains("Hindi"))
        assertTrue(print.languages.contains("English"))
        // No synthetic "Multi-audio" any more — the surviving grammar carries a real dualAudio flag.
        assertFalse(print.languages.contains("Multi-audio"))
        assertTrue(print.dualAudio)
    }

    @Test
    fun `hdr capability detected`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "movie",
            releases = listOf(
                release(
                    id = 1,
                    releaseTitle = "Movie 2160p BluRay HDR10 Dolby Vision",
                    quality = "2160p",
                    codec = "x265",
                ),
            ),
        )
        assertTrue(layout.capabilities.contains("HDR"))
        val print = layout.workPrints.first()
        assertTrue(print.hasHdr)
        assertTrue(print.hdr.contains(HdrFormat.DOLBY_VISION))
        assertEquals(Resolution.R2160, print.resolution)
        assertEquals(Codec.H265, print.codec)
        assertEquals(SourceTag.UHD_BLURAY, print.sourceTag)
    }

    @Test
    fun `capability chips aggregate honestly across prints`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "movie",
            releases = listOf(
                release(id = 1, releaseTitle = "Big 2160p WEB-DL", quality = "2160p", sources = listOf(source(1))),
                release(id = 2, releaseTitle = "Big 1080p BluRay HDR", quality = "1080p", languages = "Hindi English",
                    sources = listOf(source(2))),
            ),
        )
        assertTrue(layout.capabilities.contains("4K"))
        assertTrue(layout.capabilities.contains("HDR"))
        assertTrue(layout.capabilities.contains("1080p"))
        assertTrue(layout.capabilities.any { it.contains("audio", true) })
    }

    @Test
    fun `a bare hd label no longer fabricates a resolution`() {
        // The deleted ReleaseParser mapped a bare "HD" to 720p and "576"/"sd" to 480p by
        // guessing. The surviving model follows the server's rules and reports UNKNOWN instead
        // of inventing a rung.
        val print = moviePrint(release(id = 1, releaseTitle = "Some Movie", quality = "HD")).first()
        assertEquals(Resolution.UNKNOWN, print.resolution)
        // A plain "HD" quality token does NOT fabricate a resolution rung any more — the server
        // only recognises an explicit "720p". The badge still shows "HD" as the quality LABEL,
        // because `release_descriptor._quality_label` maps a bare hd word to the label "HD"
        // WITHOUT inventing a resolution — an honest label, not a fabricated rung.
        assertEquals("HD", print.qualityLabel)
        assertNull(print.codec)
        assertNull(print.edition)
    }

    @Test
    fun `the suspicious hd label keeps its rank and its work-level scope`() {
        // COLLAPSE PARITY. The deleted ReleaseParser read the free-text "HD" as 720p
        // (V1Resolution.fromText: wordMatch "hd" -> R720) and, with no season/episode/pack in
        // the label, gave it work-level scope (CoverageType.UNKNOWN -> a work print). The
        // surviving server-faithful grammar refuses to invent a resolution rung from a bare
        // "HD" (it stays Resolution.UNKNOWN) but STILL keeps the quality LABEL "HD"
        // (release_descriptor._quality_label does exactly this) and STILL treats it as a
        // whole-work film placed in workPrints. What must not change under the collapse is the
        // behaviour the parser was actually relied on for: the print keeps its WORK-LEVEL scope
        // and keeps its RANK below the official 1080p print — the ranking is never lost.
        val official = release(id = 2, quality = "1080p", releaseTitle = "WEB-DL x264")
        val streamed = release(id = 1, quality = "HD", releaseTitle = "Pathaan () Stream Server Cineverse")
        val layout = ReleaseLayoutBuilder.build(contentType = "movie", releases = listOf(streamed, official))

        // work-level, exactly as the deleted parser placed it (never routed into a season list).
        assertFalse(layout.isSeriesLike)
        assertEquals(2, layout.workPrints.size)
        assertTrue(layout.seasons.isEmpty())

        val rankedSuspicious = layout.workPrints.first { it.releaseId == 1 }
        // The quality WORD survives as an honest label even though no rung is invented.
        assertEquals("HD", rankedSuspicious.qualityLabel)
        assertEquals(Resolution.UNKNOWN, rankedSuspicious.resolution) // documented divergence
        // The whole-work film scope is the survivor's work-level marker (was MULTI/UNKNOWN before).
        assertEquals(CoverageType.WHOLE_WORK, rankedSuspicious.coverage)
        assertTrue(rankedSuspicious.isPacked) // one file for the whole work — not a bootleg pack

        // RANKING preserved: the official 1080p print leads, the suspicious HD was never promoted
        // above it — the collapse cannot silently lose the ordering the deleted parser produced.
        assertEquals(2, layout.workPrints.first().releaseId)
        assertEquals(1, layout.workPrints.last().releaseId)
        assertTrue(layout.workPrints.first().rankKey > rankedSuspicious.rankKey)
        assertTrue(layout.workPrints.first().isOfficialPrint)
    }

    @Test
    fun `a label naming a bridge server still renders no provenance`() {
        // Bridge-site tokens that once fed the removed service table must not leak into any
        // badge field; the badge stays a pure quality label.
        val print = moviePrint(
            release(id = 1, releaseTitle = "Movie 1080p Via Fastdl Com Vipe Common", quality = "1080p"),
        ).first()
        assertEquals("Full HD", print.qualityLabel)
        assertFalse(print.qualityLabel?.lowercase()?.contains("fastdl") == true)
        assertFalse(print.qualityLabel?.lowercase()?.contains("vipe") == true)
        assertFalse(print.qualityLabel?.lowercase()?.contains("common") == true)
        assertFalse(print.detailLine.lowercase().contains("fastdl"))
        assertFalse(print.detailLine.lowercase().contains("vipe"))
        assertFalse(print.detailLine.lowercase().contains("common"))
        assertTrue(print.isOfficialPrint)
    }

    @Test
    fun `seasons receive distinct artwork and episodes get stills only from a real pool`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "series",
            releases = listOf(
                release(id = 1, releaseTitle = "Show S01E01 1080p", season = "S01", episode = "E01"),
                release(id = 2, releaseTitle = "Show S02E01 1080p", season = "S02", episode = "E01"),
            ),
            artwork = listOf(
                "https://art.invalid/one.jpg",
                "https://art.invalid/two.jpg",
            ),
        )
        val seasons = layout.seasons.sortedBy { it.number }
        assertEquals(listOf("https://art.invalid/one.jpg", "https://art.invalid/two.jpg"), seasons.map { it.artworkUrl })
        assertEquals(
            listOf("https://art.invalid/one.jpg", "https://art.invalid/two.jpg"),
            seasons.sortedBy { it.number }.map { it.episodes.first().stillUrl },
        )
    }

    @Test
    fun `a single wide image never repeats down an episode list`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "series",
            releases = listOf(
                release(id = 1, releaseTitle = "Show S01E01 1080p", season = "S01", episode = "E01"),
                release(id = 2, releaseTitle = "Show S01E02 1080p", season = "S01", episode = "E02"),
            ),
            artwork = listOf("https://art.invalid/only.jpg"),
        )
        val season = layout.seasons.single()
        assertEquals("https://art.invalid/only.jpg", season.artworkUrl)
        // One image cannot make distinct stills; null lets the row draw its branded fallback.
        assertTrue(season.episodes.all { it.stillUrl == null })
    }

    @Test
    fun `published season posters and episode stills beat the work pool`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "series",
            releases = listOf(
                release(id = 1, releaseTitle = "Show S01E01 1080p", season = "S01", episode = "E01"),
                release(id = 2, releaseTitle = "Show S01E02 1080p", season = "S01", episode = "E02"),
                release(id = 3, releaseTitle = "Show S02E01 1080p", season = "S02", episode = "E01"),
            ),
            artwork = listOf("https://art.invalid/work-backdrop.jpg"),
            seasonArtwork = listOf(
                SeasonArtwork(kind = "season_poster", season = 1, url = "https://image.tmdb.org/s1.jpg"),
                SeasonArtwork(kind = "season_poster", season = 2, url = "https://image.tmdb.org/s2.jpg"),
                SeasonArtwork(kind = "episode_still", season = 1, episode = 1, url = "https://image.tmdb.org/e1.jpg"),
                SeasonArtwork(kind = "episode_still", season = 1, episode = 2, url = "https://image.tmdb.org/e2.jpg"),
                SeasonArtwork(kind = "episode_still", season = 2, episode = 1, url = "https://image.tmdb.org/e3.jpg"),
            ),
        )
        val s1 = layout.seasons.first { it.number == 1 }
        val s2 = layout.seasons.first { it.number == 2 }
        assertEquals("https://image.tmdb.org/s1.jpg", s1.artworkUrl)
        assertEquals("https://image.tmdb.org/s2.jpg", s2.artworkUrl)
        assertEquals(
            listOf("https://image.tmdb.org/e1.jpg", "https://image.tmdb.org/e2.jpg"),
            s1.episodes.sortedBy { it.numberWithinSeason }.map { it.stillUrl },
        )
        assertEquals("https://image.tmdb.org/e3.jpg", s2.episodes.single().stillUrl)
    }

    @Test
    fun `seasons without published art still fall back to the work pool`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "series",
            releases = listOf(
                release(id = 1, releaseTitle = "Show S01E01 1080p", season = "S01", episode = "E01"),
                release(id = 2, releaseTitle = "Show S02E01 1080p", season = "S02", episode = "E01"),
            ),
            artwork = listOf(
                "https://art.invalid/one.jpg",
                "https://art.invalid/two.jpg",
            ),
            seasonArtwork = listOf(
                SeasonArtwork(kind = "season_poster", season = 2, url = "https://image.tmdb.org/s2.jpg"),
            ),
        )
        val s1 = layout.seasons.first { it.number == 1 }
        val s2 = layout.seasons.first { it.number == 2 }
        assertEquals("https://art.invalid/one.jpg", s1.artworkUrl)
        assertEquals("https://image.tmdb.org/s2.jpg", s2.artworkUrl)
        // The un-named season still draws from the pool; the named one uses its own still.
        assertNotNull(s1.episodes.single().stillUrl)
        assertEquals("https://art.invalid/two.jpg", s2.episodes.single().stillUrl)
    }

    // "Unknown" labels (Nov 2026): the server labels a print with no
    // describable parts "Unknown print" (catalog_api.py:1043) — every One
    // Piece print on work 112505 arrives that way, and the v8 Robo shots
    // caught it as the episode title AND the quality pill, three rows over.
    // The builder drops the placeholder at construction, so the episode
    // falls back to "Episode N" in the UI — and the print carries no quality
    // label at all, so the pill is hidden instead of reading "Print"
    // (dev-cleanup, Nov 2026).

    @Test
    fun `an unknown print release carries no placeholder title`() {
        val print = moviePrint(
            release(id = 1, releaseTitle = "Unknown print", quality = "unknown"),
        ).single()
        assertNull(print.rawTitle)
        assertNull(print.qualityLabel)
        assertFalse(print.detailLine.lowercase().contains("unknown"))
    }

    @Test
    fun `an unknown print episode title falls back to the episode number`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "tv",
            releases = listOf(
                release(id = 1, releaseTitle = "Unknown print", quality = "unknown", season = "1", episode = "1"),
                release(id = 2, releaseTitle = "Unknown print", quality = "unknown", season = "1", episode = "2"),
            ),
        )
        assertTrue(layout.isSeriesLike)
        val s1 = layout.seasons.single { it.number == 1 }
        assertEquals(listOf(1, 2), s1.episodes.map { it.numberWithinSeason })
        // A null title is what the detail screen renders as "Episode N" —
        // the placeholder never reaches the row.
        assertNull(s1.episodes.first().title)
        assertNull(s1.episodes.last().title)
        assertNull(s1.episodes.first().prints.single().qualityLabel)
    }

    @Test
    fun `a print with a real quality part still labels itself`() {
        // The null above is only for prints with nothing to say: a rung,
        // a resolution, an HDR tag, a source or an edition still labels.
        // ("1080p" reads as the server's own "Full HD" rung label here —
        // the same construction the bridge-server test below uses.)
        val print = moviePrint(
            release(id = 1, releaseTitle = "Film (2024) 1080p WEB-DL", quality = "1080p"),
        ).single()
        assertEquals("Full HD", print.qualityLabel)
    }

    @Test
    fun `sub megabyte sizes are suppressed not painted as bytes`() {
        // Dev-cleanup (Nov 2026): a real video file is never 512 B — a
        // sub-MB stored size means the size itself is wrong, so the detail
        // line drops it instead of painting a raw byte count.
        assertNull(formatBytes(512L))
        assertNull(formatBytes(999_999L))
        assertNull(formatBytes(0L))
        assertEquals("1 MB", formatBytes(1L shl 20))
        assertEquals("544 MB", formatBytes(544L shl 20))
        assertEquals("15.2 GB", formatBytes((15.2 * (1L shl 30)).toLong()))
    }

    @Test
    fun `a print detail line drops unknown languages`() {
        // The v1 descriptor's alias map already refuses "Unknown", but a v2
        // print carries the server's own `audio_languages` list — and the
        // ledger holds 83,864 releases whose languages are literally
        // "Unknown" — so the detail line filters them itself.
        val print = RankedPrint(
            releaseId = 1,
            rawTitle = "A Movie",
            descriptor = ReleaseLabelParsing.describe(releaseTitle = "A Movie", quality = "1080p"),
            languages = listOf("Unknown", "Hindi", "N/A"),
            sizeBytes = null,
            coverage = CoverageType.WHOLE_WORK,
            season = null,
            episodeFrom = null,
            episodeTo = null,
            links = emptyList(),
        )
        assertEquals("Hindi", print.detailLine)
        assertFalse(print.detailLine.contains("Unknown"))
    }

    // ── B2: episode_guide ──────────────────────────────────────────────

    @Test
    fun `guide lists seasons the capped releases never mention`() {
        // One Piece in miniature: the capped list only has S01 prints,
        // but the guide names all three seasons with true totals.
        val layout = ReleaseLayoutBuilder.build(
            contentType = "series",
            releases = listOf(
                release(id = 1, releaseTitle = "Show S01E01 1080p", season = "S01", episode = "E01"),
                release(id = 2, releaseTitle = "Show S01E02 1080p", season = "S01", episode = "E02"),
            ),
            episodeGuide = listOf(
                EpisodeGuideEntry(season = 1, episodeCount = 7),
                EpisodeGuideEntry(season = 2, episodeCount = 0, packOnly = true),
                EpisodeGuideEntry(season = 3, episodeCount = 1),
            ),
        )
        assertTrue(layout.isSeriesLike)
        // Display order is newest first; the seasons themselves are all here.
        assertEquals(listOf(3, 2, 1), layout.seasons.map { it.number })
        val s1 = layout.seasons.first { it.number == 1 }
        assertEquals(7, s1.totalEpisodes)
        // Frame-audit T1 (29 Nov 2026): the guide said 7, but only 2
        // episode rows render — the screen prints the rows ("2
        // episodes"), never a count that disagrees with the list below
        // it. The guide total stays stored for diagnostics; it is no
        // longer a number the screen prints.
        assertEquals("2 episodes", s1.episodeCountLabel)
        assertEquals(2, s1.episodeCountNumber)
        assertEquals(2, s1.episodeCount)
        val s2 = layout.seasons.first { it.number == 2 }
        assertEquals(0, s2.totalEpisodes)
        assertTrue(s2.packOnly)
        assertEquals(0, s2.episodeCount)
        assertEquals("Full season", s2.episodeCountLabel)
        // A pack-only season has no numeric total, so the chips keep
        // the rows on screen (0) exactly as before B2.
        assertEquals(0, s2.episodeCountNumber)
        val s3 = layout.seasons.first { it.number == 3 }
        assertEquals(1, s3.totalEpisodes)
        // T1: no episode rows render for this season, so the screen
        // prints the rows (0), not the guide's 1.
        assertEquals("0 episodes", s3.episodeCountLabel)
        assertEquals(0, s3.episodeCountNumber)
        assertEquals(0, s3.episodeCount)
    }

    @Test
    fun `uncapped title is unchanged by its guide except for the totals`() {
        val releases = listOf(
            release(id = 1, releaseTitle = "Show S01E01 1080p", season = "S01", episode = "E01"),
            release(id = 2, releaseTitle = "Show S01E02 1080p", season = "S01", episode = "E02"),
            release(id = 3, releaseTitle = "Show S02 Complete 720p", season = "S02", episode = "Batch"),
        )
        val withoutGuide = ReleaseLayoutBuilder.build(contentType = "series", releases = releases)
        val withGuide = ReleaseLayoutBuilder.build(
            contentType = "series",
            releases = releases,
            episodeGuide = listOf(
                EpisodeGuideEntry(season = 1, episodeCount = 2),
                EpisodeGuideEntry(season = 2, episodeCount = 0, packOnly = true),
            ),
        )
        // Same seasons, same episode rows, same prints — the guide only
        // adds the totals the capped list already implied.
        assertEquals(
            withoutGuide.seasons.map { it.number to it.episodes.map { e -> e.numberWithinSeason } },
            withGuide.seasons.map { it.number to it.episodes.map { e -> e.numberWithinSeason } },
        )
        assertEquals(withoutGuide.totalPrints, withGuide.totalPrints)
        assertEquals(2, withGuide.seasons.first { it.number == 1 }.totalEpisodes)
        assertEquals(0, withGuide.seasons.first { it.number == 2 }.totalEpisodes)
        // The pack-only season reads "Full season" now, not "0 episodes".
        assertEquals("Full season", withGuide.seasons.first { it.number == 2 }.episodeCountLabel)
    }

    @Test
    fun `a print season the guide missed is not dropped`() {
        // Defensive union: a print-derived season the guide somehow
        // missed is not dropped — the guide only adds seasons.
        val layout = ReleaseLayoutBuilder.build(
            contentType = "series",
            releases = listOf(
                release(id = 1, releaseTitle = "Show S04E01 1080p", season = "S04", episode = "E01"),
            ),
            episodeGuide = listOf(EpisodeGuideEntry(season = 1, episodeCount = 7)),
        )
        assertEquals(listOf(4, 1), layout.seasons.map { it.number })
        assertEquals(7, layout.seasons.first { it.number == 1 }.totalEpisodes)
        assertNull(layout.seasons.first { it.number == 4 }.totalEpisodes)
    }

    @Test
    fun `a guide never turns a movie into a series`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "movie",
            releases = listOf(release(id = 1, releaseTitle = "Movie 1080p WEB-DL", quality = "1080p")),
            episodeGuide = listOf(EpisodeGuideEntry(season = 1, episodeCount = 7)),
        )
        assertFalse(layout.isSeriesLike)
        assertTrue(layout.seasons.isEmpty())
    }

    // ── Screenshot pass 2, issue 8 (30 Nov 2026): episode gaps ────────
    // The rows come from the prints' episode ranges, so an episode no
    // version covers never becomes a row — the list jumps 1 → 4. The
    // holes are named under the legend instead of left unexplained.

    @Test
    fun `episode gaps name the missing numbers`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "series",
            releases = listOf(
                release(id = 1, releaseTitle = "Show S01 E01 1080p", season = "S01", episode = "E01"),
                release(id = 2, releaseTitle = "Show S01 E04 1080p", season = "S01", episode = "E04"),
            ),
        )
        val season = layout.seasons.single()
        assertEquals(listOf(1, 4), season.episodes.map { it.numberWithinSeason })
        assertEquals(listOf(2..3), season.missingEpisodeRanges)
        assertEquals(
            "Episodes 2–3 aren't listed — no version covers them here.",
            season.missingEpisodesNote,
        )
    }

    @Test
    fun `a complete episode list has no gaps`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "series",
            releases = listOf(
                release(id = 1, releaseTitle = "Show S01 E01 1080p", season = "S01", episode = "E01"),
                release(id = 2, releaseTitle = "Show S01 E02 1080p", season = "S01", episode = "E02"),
                release(id = 3, releaseTitle = "Show S01 E03 1080p", season = "S01", episode = "E03"),
            ),
        )
        val season = layout.seasons.single()
        assertTrue(season.missingEpisodeRanges.isEmpty())
        assertNull(season.missingEpisodesNote)
    }

    @Test
    fun `a single missing episode reads singular`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "series",
            releases = listOf(
                release(id = 1, releaseTitle = "Show S01 E01 1080p", season = "S01", episode = "E01"),
                release(id = 2, releaseTitle = "Show S01 E03 1080p", season = "S01", episode = "E03"),
            ),
        )
        val season = layout.seasons.single()
        assertEquals(listOf(2..2), season.missingEpisodeRanges)
        assertEquals(
            "Episode 2 isn't listed — no version covers it here.",
            season.missingEpisodesNote,
        )
    }

    @Test
    fun `multiple gaps join with commas`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "series",
            releases = listOf(
                release(id = 1, releaseTitle = "Show S01 E01 1080p", season = "S01", episode = "E01"),
                release(id = 2, releaseTitle = "Show S01 E04 1080p", season = "S01", episode = "E04"),
                release(id = 3, releaseTitle = "Show S01 E07 1080p", season = "S01", episode = "E07"),
            ),
        )
        val season = layout.seasons.single()
        assertEquals(listOf(2..3, 5..6), season.missingEpisodeRanges)
        assertEquals(
            "Episodes 2–3, 5–6 aren't listed — no version covers them here.",
            season.missingEpisodesNote,
        )
    }

    @Test
    fun `a lone episode has no gaps`() {
        val layout = ReleaseLayoutBuilder.build(
            contentType = "series",
            releases = listOf(
                release(id = 1, releaseTitle = "Show S01 E01 1080p", season = "S01", episode = "E01"),
            ),
        )
        val season = layout.seasons.single()
        assertTrue(season.missingEpisodeRanges.isEmpty())
        assertNull(season.missingEpisodesNote)
    }
}
