package com.raddstream.app.data.local

import androidx.room.Dao
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query

@Dao
interface ApiResponseCacheDao {

    @Query("SELECT * FROM api_response_cache WHERE cacheKey = :cacheKey LIMIT 1")
    suspend fun get(cacheKey: String): ApiResponseCacheEntity?

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsert(row: ApiResponseCacheEntity)

    /**
     * Keep only the newest [keep] rows: a long browse cannot grow the
     * table without bound, and the oldest answers are the ones least
     * likely to be re-opened. Ties on the stamp prune arbitrarily among
     * themselves — every tied row is equally old.
     */
    @Query(
        "DELETE FROM api_response_cache WHERE cacheKey NOT IN " +
            "(SELECT cacheKey FROM api_response_cache ORDER BY cachedAtMs DESC LIMIT :keep)",
    )
    suspend fun pruneTo(keep: Int)

    @Query("DELETE FROM api_response_cache")
    suspend fun clear()
}
