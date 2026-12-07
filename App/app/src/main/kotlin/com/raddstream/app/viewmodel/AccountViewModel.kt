package com.raddstream.app.viewmodel

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.raddstream.app.data.ServerSettingsRepository
import com.raddstream.app.data.downloads.DeviceDownloadsRepository
import com.raddstream.app.data.local.FavoritePost
import com.raddstream.app.data.local.SyncedProgressDao
import com.raddstream.app.data.local.WatchHistoryDao
import com.raddstream.app.data.local.WatchHistoryMerge
import com.raddstream.app.network.models.AccountEntitlement
import com.raddstream.app.network.models.Post
import com.raddstream.app.repository.CacheRepository
import com.raddstream.app.repository.FavoritesRepository
import com.raddstream.app.sync.SyncAccountRepository
import dagger.hilt.android.lifecycle.HiltViewModel
import javax.inject.Inject
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/**
 * Everything the account screens show, in one state. Session 123: the app
 * had no profile and no dashboard. These screens read what the catalog
 * already publishes (`entitlement`, `account`) and write nothing. (The
 * coin balance, the streak, the ladder, the pass catalog and the ledger
 * history lived here until coins and daily check-in were removed
 * 2026-11-17.)
 */
data class AccountOverviewUiState(
    val isLoading: Boolean = false,
    val signedIn: Boolean = false,
    val loadError: String? = null,
    /** True when the server says this account holds a live membership. */
    val isVip: Boolean = false,
    /** The membership's end, on the server's clock (epoch seconds). */
    val vipUntil: Double = 0.0,
    /** When this account was created, on the server's clock — null when unread. */
    val createdAt: Double? = null,
    val lastSeenAt: Double? = null,
    /**
     * ST-4 (Dec 2026): the account label, as typed in Settings. It is a
     * device-local note ("shown on this device only… tell your own account
     * apart") — Profile is where it is shown, so the field finally has a
     * reader. Blank when no label was ever typed.
     */
    val accountLabel: String = "",
    /**
     * Free launch: the VIP upsell renders only while the operator's
     * quality gate is ON. The gate flag is the free-launch switch — gate
     * OFF means every viewer is premium. Defaults true (gate on) so a
     * build that has not heard from the panel yet behaves exactly as today.
     */
    val paywallVisible: Boolean = true,
    /**
     * Screenshot pass 2, issue 10 (30 Nov 2026): the Dashboard's My
     * List preview — the viewer's saved titles, newest first, as the
     * My List screen shows them ([myListDisplayPost]: suffix-stripped
     * titles). Empty until the first favorite lands; the Dashboard
     * renders its empty state from this, never from a second query.
     */
    val myList: List<Post> = emptyList(),
    /**
     * Screenshot pass 3, issue 10 (30 Nov 2026): the Library section's
     * counts. Downloads counts both download systems — the device-file
     * rows plus the engine keeps (the same two lists the Downloads
     * screen renders) — so the door's number matches the screen it
     * opens. History counts the rows the Watch History screen reads.
     * Both default 0, so the paywall tests keep rendering a fake state
     * without them.
     */
    val downloadsCount: Int = 0,
    val historyCount: Int = 0,
    /**
     * Audit Q13 (Dec 2026): the Dashboard's Continue Watching rail — the
     * same merged resume rows Home shows ([WatchHistoryMerge.merge] over
     * the local rows plus the server's newer positions, refused ids
     * filtered by [AdultPolicy]), as [ResumeTile]s. Empty until the first
     * play; the Dashboard renders no rail section at all then.
     */
    val continueWatching: List<ResumeTile> = emptyList(),
    /**
     * Audit Q13 (Dec 2026): the "hours watched" stat — the sum of the
     * recorded stop positions over the merged history rows
     * ([WatchHistoryMerge.mergeAll], finished titles included). It is the
     * best the recorded data can say: the position where viewing stopped
     * on each scope, added up. Seeks forward inflate it and re-watches of
     * one scope count once (the merge keeps the newest position per
     * scope), so it is an approximation, never a playback-time meter.
     */
    val watchedMs: Long = 0L,
)

@HiltViewModel
class AccountViewModel @Inject constructor(
    private val syncAccountRepository: SyncAccountRepository,
    private val settingsRepository: ServerSettingsRepository,
    private val favoritesRepository: FavoritesRepository,
    private val deviceDownloadsRepository: DeviceDownloadsRepository,
    private val cacheRepository: CacheRepository,
    private val watchHistoryDao: WatchHistoryDao,
    private val syncedProgressDao: SyncedProgressDao,
) : ViewModel() {

    private val _uiState = MutableStateFlow(AccountOverviewUiState())
    val uiState = _uiState.asStateFlow()

    init {
        // Free launch: the quality-gate flag is the free-launch switch.
        // Gate OFF hides the paywall surfaces on the account screens.
        viewModelScope.launch {
            settingsRepository.qualityGateEnabled.collect { enabled ->
                _uiState.update { it.copy(paywallVisible = enabled) }
            }
        }
        // ST-4 (Dec 2026): the label rides the same store Settings writes
        // — Profile is its reader, so the two can never disagree.
        viewModelScope.launch {
            settingsRepository.accountLabel.collect { label ->
                _uiState.update { it.copy(accountLabel = label.orEmpty()) }
            }
        }
        // Screenshot pass 2, issue 10 (30 Nov 2026): the Dashboard's My
        // List preview rides the same flows My List itself reads — the
        // saved rows plus the refused-ids ledger — through the same
        // listing rule ([AdultPolicy.listableRows]), so a row the list
        // hides never surfaces on the Dashboard either. The rows are
        // display-mapped exactly as My List maps them, so a title reads
        // the same in both places.
        viewModelScope.launch {
            combine(
                favoritesRepository.getAllFavorites(),
                favoritesRepository.observeRefusedIds(),
            ) { favorites, refused ->
                AdultPolicy.listableRows(
                    rows = favorites,
                    flagOf = FavoritePost::is18Plus,
                    refusedOf = { it.id in refused },
                ).map(::myListDisplayPost)
            }.collect { posts ->
                _uiState.update { it.copy(myList = posts) }
            }
        }
        // Screenshot pass 3, issue 10 (30 Nov 2026): the Library
        // section's counts ride the same flows the destination screens
        // read — the device downloads, the engine keeps (already
        // DELETED-filtered by [CacheRepository.tasksFlow]), and the
        // watch history (the same limit the history screen reads, so
        // the door's number matches the screen it opens). The two
        // download systems add: the Downloads screen renders both lists
        // under one roof, so the count must too.
        viewModelScope.launch {
            combine(
                deviceDownloadsRepository.downloads,
                cacheRepository.tasksFlow(),
                watchHistoryDao.observeRecent(WatchHistoryMerge.HISTORY_LIMIT * 2),
                syncedProgressDao.observeRecent(WatchHistoryMerge.DEFAULT_LIMIT * 2),
                favoritesRepository.observeRefusedIds(),
            ) { downloads, keeps, history, synced, refused ->
                // Audit Q13 (Dec 2026): the Dashboard's Continue Watching
                // rail and "hours watched" ride this same combine — the
                // merge is Home's exact one (local rows plus the server's
                // newer positions, resumable only, newest first), and the
                // refused-ids filter is the same AdultPolicy gate, so the
                // Dashboard never shows a row Home would hide. The hours
                // sum runs over mergeAll (finished titles included) — see
                // the watchedMs KDoc for what the number is and is not.
                val resumeTiles = AdultPolicy.listableRows(
                    rows = WatchHistoryMerge.merge(history, synced),
                    flagOf = { null },
                    refusedOf = { it.postId in refused },
                ).mapNotNull { ResumeTile.of(it) }
                val watched = WatchHistoryMerge.mergeAll(history, synced).sumOf { it.positionMs }
                DashboardCounts(
                    downloadsCount = downloads.size + keeps.size,
                    historyCount = history.size,
                    continueWatching = resumeTiles,
                    watchedMs = watched,
                )
            }
                // 1-23: a corrupt Room DB throws on the first query — a
                // torn file must zero the counts, never crash the launch.
                .catch {
                    emit(
                        DashboardCounts(
                            downloadsCount = 0,
                            historyCount = 0,
                            continueWatching = emptyList(),
                            watchedMs = 0L,
                        ),
                    )
                }
                .collect { counts ->
                    _uiState.update {
                        it.copy(
                            downloadsCount = counts.downloadsCount,
                            historyCount = counts.historyCount,
                            continueWatching = counts.continueWatching,
                            watchedMs = counts.watchedMs,
                        )
                    }
                }
        }
        viewModelScope.launch {
            syncAccountRepository.signedIn.collect { signedIn ->
                _uiState.update { it.copy(signedIn = signedIn) }
                // A guest has nothing to read, so the screens must not sit
                // on "loading" forever waiting for a read that never comes.
                if (signedIn) refresh() else _uiState.update { it.copy(isLoading = false) }
            }
        }
    }

    /** One read of everything the account screens show. A failure leaves the last good values standing and says so, never zeroes them. */
    fun refresh() {
        viewModelScope.launch {
            _uiState.update { it.copy(isLoading = true, loadError = null) }
            try {
                val entitlement: AccountEntitlement? = syncAccountRepository.refreshEntitlement()
                val info = syncAccountRepository.loadAccountInfo()
                _uiState.update {
                    it.copy(
                        isLoading = false,
                        isVip = entitlement?.vip ?: it.isVip,
                        vipUntil = entitlement?.vipUntil ?: it.vipUntil,
                        createdAt = info?.createdAt ?: it.createdAt,
                        lastSeenAt = info?.lastSeenAt ?: it.lastSeenAt,
                    )
                }
            } catch (_: Exception) {
                _uiState.update {
                    it.copy(
                        isLoading = false,
                        loadError = "Couldn't reach the catalog — showing what was last read.",
                    )
                }
            }
        }
    }

    /** Sign out on this device: the code is dropped locally and the catalog is told to revoke it. */
    fun signOut() {
        viewModelScope.launch {
            syncAccountRepository.signOut()
            _uiState.update {
                AccountOverviewUiState(signedIn = false)
            }
        }
    }
}

/**
 * Audit Q13 (Dec 2026): what the Dashboard's library combine produces in
 * one emission — the two door counts plus the Continue Watching tiles and
 * the watched-time sum, so the state update stays one copy.
 */
private data class DashboardCounts(
    val downloadsCount: Int,
    val historyCount: Int,
    val continueWatching: List<ResumeTile>,
    val watchedMs: Long,
)
