package com.raddstream.app.ui.components

import com.raddstream.app.network.models.Post
import java.util.Locale

/**
 * App-design audit (2026-11-12): the app spoke in server words and rendered
 * raw numbers it had never validated. These pure helpers are the one place
 * that translation happens, so a screen never invents its own wording for
 * the same fact — and every rule here is unit-tested, because a rendering
 * bug ("★ 100.0", a literal "/PLOT" line) is only ever caught by a test
 * that feeds the bad input in.
 *
 * Rules:
 * - Ratings are 0–10. A 0–100 value (the catalog's old scale) is divided
 *   by 10; anything else unparseable or out of range renders nothing.
 * - Synopsis text never shows a section marker: lines that are only a
 *   "/WORD" marker ("/PLOT", "/SYNOPSIS", ...) are dropped.
 * - Quality bands carry an honest per-hour data estimate, in the same
 *   words the player quality sheet already uses.
 * - A title shown twice on one screen is the same title twice: rails
 *   dedupe on the work identity, not the row id.
 * - A displayed title never repeats what the meta line already states:
 *   a trailing year, language or type suffix is stripped ([detailTitle]),
 *   so "No Hard Feelings (2023) English Movie" paints as "No Hard
 *   Feelings" above a meta line that already reads "2023 · Movie ·
 *   English".
 */
object UserWords {

    /**
     * The rating to paint for a raw catalog value, or null when nothing
     * honest can be shown. "100.0" becomes "10.0" (the old 0–100 scale);
     * "8.6" stays "8.6"; "abc", "-1", "101" and blanks show no badge.
     * A 0.0 means "no rating recorded", not "rated zero" — it paints
     * nothing, so a tile never reads "★ 0.0" for an unrated film.
     */
    fun displayRating(raw: String?): String? {
        val value = raw?.trim()?.toDoubleOrNull() ?: return null
        val onTen = when {
            value <= 0 -> return null
            value <= 10.0 -> value
            value <= 100.0 -> value / 10.0
            else -> return null
        }
        return String.format(Locale.US, "%.1f", onTen)
    }

    /**
     * Drop section-marker lines ("/PLOT", "/SYNOPSIS", ...) from synopsis
     * text. A marker is a line whose first non-blank characters are "/"
     * followed by letters only. Ordinary text — including a "/" inside a
     * sentence — is untouched.
     */
    /**
     * Screenshot pass 3 (30 Nov 2026): a synopsis's literal escape
     * sequences, as text. 440 catalog synopses carry the four characters
     * `\r\n` (backslash-r-backslash-n) instead of a line break — post
     * 61197 (One Piece: East Blue) painted "...Pirates.\r\n\r\nMonk..."
     * on Detail — and 324 carry a real CR/LF. Both are paragraph breaks
     * in the source, not content: the painter must never see them.
     * Real CR/LF become a space as well, so a multi-paragraph synopsis
     * reads as one flowing description. Pure string work.
     */
    internal fun normalizeSynopsisBreaks(text: String): String =
        text
            .replace(Regex("\\\\[rnt]"), " ")
            .replace('\r', ' ')
            .replace('\n', ' ')
            .replace('\t', ' ')
            .replace(Regex("\\s+"), " ")
            .trim()

    /**
     * Frame-audit T4 (29 Nov 2026): strip a download-site SEO prefix
     * from a synopsis and return the clean text — or null when no clean
     * synopsis survives, so the screen hides the description instead of
     * showing the spam. The catalog's descriptions are scraped site
     * blurbs: "The Penguin Watch Online Full Season Desi Cinemas Tv
     * playdesi download in HD Print Free Desicinema Movies. With the
     * city in peril …" keeps only the sentence from "With the city…";
     * "Watch & download My Penguin Friend (2024) Hindi Dubbed on in
     * 100MB, 300MB, 480p, 720p & 1080p HEVC. Dual audio, ESubs" is
     * spam in every sentence, so it returns null. A sentence is spam
     * when it reads like a download blurb — watch/download words,
     * file sizes, resolutions, codec tags, dub/sub shorthand, or a
     * site name — never from the words of a real synopsis sentence.
     * Pure, so the unit test pins the two audit cases.
     */
    fun cleanSynopsis(text: String): String? {
        val sentences = normalizeSynopsisBreaks(text).split(Regex("(?<=[.!?])\\s+"))
            .map { it.trim() }
            .filter { it.isNotBlank() }
        if (sentences.isEmpty()) return null
        val firstReal = sentences.indexOfFirst { !isDownloadSpamSentence(it) }
        if (firstReal < 0) return null
        val kept = sentences.drop(firstReal).joinToString(" ").trim()
        // A stub is not a synopsis — a lone fragment survives only as
        // a sentence, never as a description.
        return kept.takeIf { it.length >= 20 }
    }

    private fun isDownloadSpamSentence(sentence: String): Boolean {
        val lower = sentence.lowercase()
        return SPAM_SENTENCE_MARKERS.any { marker -> lower.contains(marker) }
    }

    private val SPAM_SENTENCE_MARKERS = listOf(
        "watch online", "watch & download", "watch and download",
        "download", "desi cinema", "desicinema", "playdesi",
        "100mb", "300mb", "480p", "720p", "1080p", "2160p",
        "hevc", "esubs", "e-subs", "dual audio", "hindi dubbed",
        "hd print", "free download", "in hd",
    )

    /**
     * Frame-audit T5 (29 Nov 2026): the app-side guard for poster
     * re-attach — the MASTERPLAN poster sat on unrelated titles ("My
     * Penguin Friend", "Toy Story 5"). Given the posts on screen, this
     * returns every poster URL used by two or more DISTINCT works,
     * mapped to those works' display titles. Same work filed twice is
     * not a hit (the rails already dedupe that by work identity); the
     * same poster on two different works is. Pure, so the unit test
     * pins the audit case; the caller records one diagnostics WARNING
     * per URL, so the re-attach lands in Settings > Diagnostics >
     * Problems for the operator instead of passing silently.
     */
    fun sharedPosterUrls(posts: List<Post>): Map<String, List<String>> =
        posts.filter { !it.posterUrl.isNullOrBlank() }
            .groupBy { it.posterUrl!!.trim() }
            .mapValues { (_, rows) ->
                rows.map { it.displayTitle.trim() }
                    .filter { it.isNotBlank() }
                    .distinct()
            }
            .filterValues { titles -> titles.size >= 2 }

    fun stripSectionMarkers(text: String): String {
        val marker = Regex("""^/[A-Za-z][A-Za-z ]*$""")
        // Screenshot pass 3 (30 Nov 2026): the literal `\r\n` sequences
        // (see [normalizeSynopsisBreaks]) become real line breaks first —
        // otherwise a "/Story" marker glued to the synopsis by a literal
        // escape is one line with the text, and the filter below cannot
        // see it as a line of its own. The pair collapses to ONE break:
        // replacing each escape on its own turns `\r\n` into two breaks,
        // and the marker's removal leaves blank lines behind (the
        // synopsisDropsAMarkerGluedByLiteralEscapes failure, CI 46403577601).
        return text
            .replace(Regex("\\\\r\\\\n"), "\n")
            .replace(Regex("\\\\[rnt]"), "\n").lineSequence()
            .filterNot { marker.matches(it.trim()) }
            .joinToString("\n")
            .trim()
    }

    /**
     * Honest data use for one quality band, or null when the band names
     * no known quality. The numbers match the player quality sheet
     * ([com.raddstream.app.player.qualityCostPerHour]) — one table, two
     * readers, so the detail screen can never quote a different cost
     * than the picker the viewer is about to tap.
     */
    fun dataEstimateForQuality(band: String): String? = when (band.trim().lowercase()) {
        "2160p", "4k", "uhd" -> "≈ 7–11 GB/hour"
        "1080p", "fullhd", "fhd" -> "≈ 3 GB/hour"
        "720p", "hd" -> "≈ 1.5 GB/hour"
        "480p" -> "≈ 700 MB/hour"
        "360p", "sd" -> "≈ 300 MB/hour"
        else -> null
    }

    /**
     * Make a long unbroken title breakable on word boundaries only.
     * Compose breaks a token like "Kesariya@100" mid-token when the card
     * is too narrow ("Kesariya@1 / 00"). A zero-width space before "@"
     * and after "-", "/" and "_" gives the layout a boundary to use —
     * "@100" itself is never split — and the characters are invisible
     * and unheard (the spoken title is the raw string, elsewhere).
     */
    fun breakableTitle(title: String): String = title
        .replace("@", "\u200B@")
        .replace("-", "-\u200B")
        .replace("/", "/\u200B")
        .replace("_", "_\u200B")

    /**
     * M2 (home review, Nov 2026): Compose's Ellipsis cuts at the last
     * fitting character, not the last word ("Strange New W…"). Given the
     * index where the layout cut the text (the first character not shown),
     * back off to the previous word boundary and append "…" — so the cut
     * lands between words. Returns the input unchanged when the cut is
     * already at a boundary, or when there is no earlier boundary to back
     * off to (one long word fills the line). Video audit #11: also returns
     * the input unchanged when backing off would leave a bare stub — a
     * single short word ("The…", "A…") — because a stub says less than
     * the mid-word cut it replaced ("The Icebl…"). A kept fragment of two
     * or more words, or one word of eight or more letters, is a real
     * fragment and still trims. Pure string work, so the boundary rule is
     * assertable without a layout.
     *
     * The stub guard is a TITLE rule. A meta line's segments are not
     * title words — "97%" is a complete match-percent segment, not a
     * stub — so [com.raddstream.app.ui.components.trimMetaLineToWordBoundary]
     * passes `stubGuard = false` and keeps trimming to it.
     */
    fun trimToWordBoundary(text: String, cutIndex: Int, stubGuard: Boolean = true): String {
        if (cutIndex <= 0 || cutIndex >= text.length) return text
        if (text[cutIndex].isWhitespace() || text[cutIndex - 1].isWhitespace()) return text
        // Screenshot pass 3 (30 Nov 2026): a non-breaking space is a word
        // boundary too. Scraped titles carry U+00A0 separators (and
        // Character.isWhitespace does NOT count U+00A0), so a title whose
        // only separator is one read as having no boundary at all and the
        // trim returned the mid-word cut unchanged.
        val boundary = maxOf(
            text.lastIndexOf(' ', cutIndex - 1),
            text.lastIndexOf('\u00A0', cutIndex - 1),
        )
        if (boundary <= 0) return text
        val kept = text.substring(0, boundary)
        // A stub is a lone short word: "The", "A", "It" — the cut backed
        // off past the only word that fit. Keep the layout's own cut
        // instead; the mid-word ellipsis shows strictly more of the title.
        if (stubGuard && !kept.contains(' ') && !kept.contains('\u00A0') && kept.length < 8) return text
        return "$kept…"
    }

    /**
     * The work identity for cross-rail dedupe: the catalog's work ref when
     * it has one, else the normalised title + year. Two rows of one film —
     * two prints, two mirrors — share one key, so the same title can never
     * appear twice on one Home screen.
     */
    fun workKey(workRef: String?, title: String, year: Int?): String {
        val ref = workRef?.trim()?.lowercase()
        if (!ref.isNullOrBlank()) return "work:$ref"
        return "title:${normalizeDedupTitle(title)}:${year ?: ""}"
    }

    /**
     * The title + year half of the work identity — the key two rows of
     * one film share even when the server filed them under DIFFERENT
     * work refs. [workKey] prefers the ref, so twins with different refs
     * never match on it; the title + year key is the second lock (Revyl
     * 3407: "Bodycam" 2026 twice in "For you" under different refs).
     */
    fun titleYearKey(title: String, year: Int?): String = workKey(null, title, year)

    /**
     * The title to paint for a detail page: the server's own display
     * title when it sent one, else the clean title, else the raw title —
     * each stripped of any year/language/type suffix the meta line
     * already states. A blank display title is no title at all, never a
     * reason to paint nothing.
     */
    fun detailTitle(
        displayTitle: String?,
        cleanTitle: String?,
        title: String,
        year: Int?,
        contentType: String?,
        languages: List<String>,
    ): String {
        val base = displayTitle?.takeIf { it.isNotBlank() }
            ?: cleanTitle?.takeIf { it.isNotBlank() }
            ?: title
        return stripTitleSuffixes(base, year, contentType, languages)
    }

    /**
     * Strip the suffixes a catalog title carries that the meta line
     * already states, applied until the title stops changing: a trailing
     * "(YYYY)" that is the post's year (or any year when the post has
     * none), a trailing language word that is one of the post's own
     * languages, a trailing season range ("S1-S2", "S01–S03", "Season 2")
     * the meta line (hero) and the episode section (Detail) already
     * state, and a trailing "Movie"/"Full Movie" for a movie or
     * "Series"/"TV Series" for a series. Only the tail is ever touched —
     * "The English Patient" keeps its English, "1917" keeps its year,
     * and a mid-title "(2023)" (as in "No Hard Feelings (2023) v2 – …")
     * survives, because the server's display title is the answer for
     * that shape, not a strip. Pure string work, so the rule is
     * assertable without a layout.
     *
     * Screenshot pass 2, issue 8 (30 Nov 2026): a trailing episode
     * range "(EP 5-20)" is the slice the catalog filed this work
     * under, and the episode section already states it — the header
     * title must not carry it, or the rail "(EP 5-20)" reads against
     * "Season 1 — 26 episodes". Same remainder guard as the season
     * range: a title that IS the marker keeps it.
     */
    fun stripTitleSuffixes(
        title: String,
        year: Int?,
        contentType: String?,
        languages: List<String>,
    ): String {
        var current = title.trim()
        if (current.isEmpty()) return current
        val type = contentType?.trim()?.lowercase().orEmpty()
        val isMovie = type == "movie"
        val isSeries = "series" in type || "season" in type
        val knownLanguages = languages
            .map { it.trim().lowercase() }
            .filter { it.isNotBlank() }
            .toSet()
        val yearSuffix = Regex("""\(\s*(\d{4})\s*\)\s*$""")
        // Trailing season range, three shapes: "S1-S2" / "S01–S03"
        // (dash or en dash, optional spaces), "Season 2" / "Season 1-2",
        // and a bare "S1". The leading whitespace is required, so a title
        // that IS a season token keeps it — the remainder guard below is
        // the second half of that rule.
        val seasonSuffixes = listOf(
            Regex("""\s+S\d{1,2}\s*[-–—]\s*S?\d{1,2}\s*$""", RegexOption.IGNORE_CASE),
            Regex("""\s+Season\s+\d{1,2}(?:\s*[-–—]\s*\d{1,2})?\s*$""", RegexOption.IGNORE_CASE),
            Regex("""\s+S\d{1,2}\s*$""", RegexOption.IGNORE_CASE),
        )
        // Trailing episode range — "(EP 5-20)", "(EP5-20)", "(E 5-20)",
        // "(Episode 5-20)": the slice the catalog filed this work
        // under, stated already by the episode section. The dash must
        // carry a second number, so a single "(EP 5)" never strips.
        val episodeRangeSuffix =
            Regex("""\s*\(\s*(?:EPISODES?|EPISODE|EP|E)\s*\.?\s*\d{1,3}\s*[-–—]\s*(?:EP\s*\.?\s*)?\d{1,3}\s*\)\s*$""", RegexOption.IGNORE_CASE)
        // Four passes are enough for every real suffix stack
        // ("(2023) English Movie" needs three: type, language, year);
        // the loop stops the moment a pass changes nothing.
        var changed: Boolean
        var passes = 0
        do {
            changed = false
            var next = current
            // Trailing "(YYYY)" — the post's year, or any year when the
            // post carries none. The parens must be the last thing on
            // the line, so "Apollo 13 (1995)" keeps its 13.
            yearSuffix.find(next)?.let { match ->
                val suffixYear = match.groupValues[1].toIntOrNull()
                if (suffixYear != null && (year == null || suffixYear == year)) {
                    next = next.substring(0, match.range.first).trim()
                }
            }
            // Trailing language word — only a word the post itself
            // lists, so a title that happens to end in a language name
            // the catalog never recorded keeps it.
            if (knownLanguages.isNotEmpty()) {
                val lastWord = next.substringAfterLast(' ', "").lowercase()
                if (lastWord in knownLanguages) {
                    next = next.substring(0, next.length - lastWord.length).trim()
                }
            }
            // Trailing type word — only the type the post itself is.
            next = when {
                isMovie && next.endsWith("Full Movie", ignoreCase = true) ->
                    next.dropLast("Full Movie".length).trim()
                isMovie && next.endsWith("Movie", ignoreCase = true) ->
                    next.dropLast("Movie".length).trim()
                isSeries && next.endsWith("TV Series", ignoreCase = true) ->
                    next.dropLast("TV Series".length).trim()
                isSeries && next.endsWith("Series", ignoreCase = true) ->
                    next.dropLast("Series".length).trim()
                else -> next
            }
            // Trailing season range — the seasons live in the meta line,
            // not the title. Runs inside the same loop, so a year the
            // range was hiding ("Show (2026) S1-S2") falls to the year
            // pass on the next round.
            for (seasonPattern in seasonSuffixes) {
                seasonPattern.find(next)?.let { match ->
                    val remainder = next.substring(0, match.range.first).trim()
                    if (remainder.isNotBlank()) next = remainder
                }
            }
            // Trailing episode range — the slice lives in the episode
            // section, not the title. Same remainder guard as the
            // season range, and inside the same loop, so a year the
            // range was hiding falls to the year pass next round.
            episodeRangeSuffix.find(next)?.let { match ->
                val remainder = next.substring(0, match.range.first).trim()
                if (remainder.isNotBlank()) next = remainder
            }
            if (next != current) {
                current = next
                changed = true
            }
            passes++
        } while (changed && passes < 4)
        return current
    }

    /** Lowercase, punctuation to spaces: the title half of a dedupe key. */
    fun normalizeDedupTitle(title: String): String =
        title.lowercase()
            .replace(Regex("[^a-z0-9]+"), " ")
            .trim()

    /**
     * Drop items whose work key was already shown on this screen. [keyOf]
     * is the work identity (work ref, or normalised title + year) — never
     * the row id, because the same film filed twice has two row ids.
     * Returns the kept items and the grown seen set, so rails filter in
     * order, first rail wins.
     *
     * [keyOf2] (Revyl 3407, 11 Dec 2026): the second identity — the
     * title + year key — tracked alongside [keyOf]. A row is a duplicate
     * when EITHER key was seen, because the newest feed files one film
     * under several DIFFERENT work refs ("Bodycam" 2026 twice), so the
     * ref key alone never matched the twins. Both keys land in the seen
     * set and in the same-rail index, so the [prefer] swap and the
     * cross-rail drop both answer on either key. Null keeps the old
     * single-key behaviour.
     *
     * [prefer] (video audit issue 39, Nov 2026): when a later row in the
     * same rail carries the same key, the winner of
     * `prefer(kept, candidate)` takes the slot — the position stays the
     * first row's, the content may be the better row's. A key already in
     * [seen] from an earlier rail still drops outright: the preference
     * only ever chooses between rows of this rail.
     */
    fun <T> dedupeAcrossRails(
        items: List<T>,
        seen: Set<String>,
        keyOf: (T) -> String,
        prefer: ((existing: T, candidate: T) -> T)? = null,
        keyOf2: ((T) -> String)? = null,
    ): Pair<List<T>, Set<String>> {
        val kept = ArrayList<T>(items.size)
        val keptIndexByKey = HashMap<String, Int>()
        val next = seen.toMutableSet()
        for (item in items) {
            val key = keyOf(item)
            val key2 = keyOf2?.invoke(item).orEmpty()
            if (key.isBlank() && key2.isBlank()) {
                kept.add(item)
                continue
            }
            val existingIndex = (if (key.isNotBlank()) keptIndexByKey[key] else null)
                ?: (if (key2.isNotBlank()) keptIndexByKey[key2] else null)
            // A row is new only when NEITHER key was seen before — from
            // this rail or an earlier one. The freshness check must read
            // BEFORE adding: when the two keys are the same string (a
            // ref-less row, where workKey already falls through to
            // title + year), `next.add(key)` then `next.add(key2)` returns
            // false the second time and the row wrongly drops (CI run
            // 48715038981: every ref-less rail emptied after its first
            // tile). Both keys are still recorded even for a dropped
            // twin, so a third twin under the same ref drops too.
            val keySeen = key.isNotBlank() && key in next
            val key2Seen = key2.isNotBlank() && key2 != key && key2 in next
            if (key.isNotBlank()) next.add(key)
            if (key2.isNotBlank()) next.add(key2)
            if (existingIndex == null && !keySeen && !key2Seen) {
                val idx = kept.size
                if (key.isNotBlank()) keptIndexByKey[key] = idx
                if (key2.isNotBlank() && key2 != key) keptIndexByKey[key2] = idx
                kept.add(item)
            } else if (existingIndex != null && prefer != null) {
                kept[existingIndex] = prefer(kept[existingIndex], item)
            }
        }
        return kept to next
    }

    /**
     * Video audit issue 39 (Nov 2026): of two rows for one work, prefer
     * the metadata-complete one — a poster and a rating beat a bare row,
     * so a tile never reads "2026" with no star while its twin carries
     * "2026 · ★ 8.3". The winner keeps the first row's position (the
     * dedupe owns the order); a tie keeps the existing row, so a complete
     * first row is never swapped for an identical twin. Pure, so the
     * choice is assertable without a layout. A rating of "0.0" or an
     * unparseable one counts as no rating ([displayRating]) — and no
     * rating is ever invented here: a work with no rating on ANY row
     * still paints none, and that gap belongs to the catalog data.
     */
    fun preferCompletePost(existing: Post, candidate: Post): Post {
        fun score(post: Post): Int {
            var score = 0
            if (!post.posterUrl.isNullOrBlank()) score++
            if (displayRating(post.imdbRating) != null) score++
            return score
        }
        return if (score(candidate) > score(existing)) candidate else existing
    }
}
