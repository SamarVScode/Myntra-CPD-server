import { LRUCache } from 'lru-cache';
import { config } from './config.js';

/**
 * In-memory LRU cache (zero extra infra, ideal for single Render Free instance).
 * Uses O(1) version-key invalidation so flushing after daily GAS ingestion is instant.
 */
export class CacheStore {
  constructor({ ttlSeconds, maxEntries }) {
    this.ttlMs = ttlSeconds * 1000;
    this.ttlSeconds = ttlSeconds;
    this.version = 1;
    this.lastRunId = null;
    this.lastRunCheckAt = 0;
    this.hits = 0;
    this.misses = 0;
    this.mode = 'memory';

    this.lru = new LRUCache({
      max: maxEntries,
      ttl: this.ttlMs,
    });
  }

  makeKey(prefix, params) {
    const canonical = canonicalize(params);
    return `cpd:v${this.version}:${prefix}:${canonical}`;
  }

  async get(key) {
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
});
