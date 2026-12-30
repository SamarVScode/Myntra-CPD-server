import { LRUCache } from 'lru-cache';
import Redis from 'ioredis';
import { config } from './config.js';

/**
 * Unified cache adapter:
 *  - Default: fast in-memory LRU cache (zero extra infra, ideal for single Render Free instance)
 *  - Optional: Upstash Free Redis when REDIS_URL is configured
 *
 * Uses O(1) version-key invalidation so flushing after daily GAS ingestion is instant.
 */
export class CacheStore {
  constructor({ ttlSeconds, maxEntries, redisUrl }) {
    this.ttlMs = ttlSeconds * 1000;
    this.ttlSeconds = ttlSeconds;
    this.version = 1;
    this.lastRunId = null;
    this.lastRunCheckAt = 0;
    this.hits = 0;
    this.misses = 0;

    this.lru = new LRUCache({
      max: maxEntries,
      ttl: this.ttlMs,
    });

    this.redis = null;
    this.mode = 'memory';
    if (redisUrl) {
      try {
        this.redis = new Redis(redisUrl, {
          maxRetriesPerRequest: 2,
          lazyConnect: true,
          enableOfflineQueue: false,
        });
        this.redis.on('error', (err) => {
          console.warn('[cache] Redis error, falling back to memory:', err.message);
        });
        this.redis.connect().then(() => {
          this.mode = 'redis';
          console.log('[cache] Connected to Redis');
        }).catch((err) => {
          console.warn('[cache] Redis connect failed, using memory LRU:', err.message);
          this.redis = null;
        });
      } catch (err) {
        console.warn('[cache] Redis init failed, using memory LRU:', err.message);
      }
    }
  }

  makeKey(prefix, params) {
    const canonical = canonicalize(params);
    return `cpd:v${this.version}:${prefix}:${canonical}`;
  }

  async get(key) {
    if (this.redis && this.mode === 'redis') {
      try {
        const raw = await this.redis.get(key);
        if (raw !== null) {
          this.hits++;
          return JSON.parse(raw);
        }
      } catch (err) {
        console.warn('[cache] Redis get failed:', err.message);
      }
    }
    const mem = this.lru.get(key);
    if (mem !== undefined) {
      this.hits++;
      return mem;
    }
    this.misses++;
    return undefined;
  }

  async set(key, value) {
    this.lru.set(key, value);
    if (this.redis && this.mode === 'redis') {
      try {
        await this.redis.set(key, JSON.stringify(value), 'EX', this.ttlSeconds);
      } catch (err) {
        console.warn('[cache] Redis set failed:', err.message);
      }
    }
  }

  flush(reason = 'manual') {
    this.version++;
    this.lru.clear();
    console.log(`[cache] Flushed (reason=${reason}, newVersion=${this.version})`);
    return this.version;
  }

  /** Periodically check Supabase latest_run_id in case GAS flush ping missed. */
  async ensureFresh(fetchLatestRunId) {
    const now = Date.now();
    if (now - this.lastRunCheckAt < config.runCheckIntervalMs) return;
    this.lastRunCheckAt = now;
    try {
      const latestId = await fetchLatestRunId();
      if (this.lastRunId !== null && latestId !== this.lastRunId) {
        this.flush(`new_run_${latestId}`);
      }
      this.lastRunId = latestId;
    } catch (err) {
      console.warn('[cache] latest_run_id check failed:', err.message);
    }
  }

  stats() {
    return {
      mode: this.mode,
      version: this.version,
      entries: this.lru.size,
      hits: this.hits,
      misses: this.misses,
      lastRunId: this.lastRunId,
    };
  }
}

export function canonicalize(obj) {
  if (!obj || typeof obj !== 'object') return String(obj ?? '');
  if (Array.isArray(obj)) return JSON.stringify([...obj].sort());
  const sorted = {};
  for (const k of Object.keys(obj).sort()) {
    const v = obj[k];
    if (v === undefined || v === null || v === '') continue;
    sorted[k] = Array.isArray(v) ? [...v].sort() : v;
  }
  return JSON.stringify(sorted);
}

export const cache = new CacheStore({
  ttlSeconds: config.cacheTtlSeconds,
  maxEntries: config.cacheMaxEntries,
  redisUrl: config.redisUrl,
});
