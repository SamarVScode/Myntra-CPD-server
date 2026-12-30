import test from 'node:test';
import assert from 'node:assert/strict';
import { CacheStore, canonicalize } from '../src/cache.js';
import {
  baseFilterSchema,
  hubQuerySchema,
  triggerIngestSchema,
  assertValidDateWindow,
  toRpcFilterParams,
} from '../src/validate.js';

test('canonicalize sorts keys and arrays deterministically', () => {
  const a = canonicalize({ end_date: '2026-12-28', start_date: '2026-12-20', zones: ['West', 'East'], empty: '' });
  const b = canonicalize({ zones: ['East', 'West'], start_date: '2026-12-20', end_date: '2026-12-28' });
  assert.equal(a, b);
});

test('CacheStore handles get/set/flush with O(1) version bump', async () => {
  const store = new CacheStore({ ttlSeconds: 60, maxEntries: 10, redisUrl: '' });
  const key1 = store.makeKey('kpis', { start_date: '2026-12-28', end_date: '2026-12-28' });
  assert.equal(await store.get(key1), undefined);
  await store.set(key1, { total_breaches: 18539 });
  assert.deepEqual(await store.get(key1), { total_breaches: 18539 });

  const newVer = store.flush('test');
  assert.equal(newVer, 2);
  const key2 = store.makeKey('kpis', { start_date: '2026-12-28', end_date: '2026-12-28' });
  assert.notEqual(key1, key2);
  assert.equal(await store.get(key2), undefined);
});

test('baseFilterSchema parses CSV multi-selects and converts to RPC params', () => {
  const parsed = baseFilterSchema.parse({
    start_date: '2026-12-01',
    end_date: '2026-12-28',
    mensa_als: 'Sudhanshu Ranjan, Anil Rathour ',
    statuses: 'Undelivered_HeavyLoad',
  });
  const rpc = toRpcFilterParams(parsed);
  assert.equal(rpc.p_start_date, '2026-12-01');
  assert.deepEqual(rpc.p_mensa_als, ['Sudhanshu Ranjan', 'Anil Rathour']);
  assert.deepEqual(rpc.p_statuses, ['Undelivered_HeavyLoad']);
  assert.equal(rpc.p_zones, null);
});

test('hubQuerySchema enforces defaults and bounds', () => {
  const parsed = hubQuerySchema.parse({
    start_date: '2026-12-28',
    end_date: '2026-12-28',
  });
  assert.equal(parsed.group_by, 'dc_code');
  assert.equal(parsed.sort_dir, 'desc');
  assert.equal(parsed.limit, 100);
  assert.throws(() => hubQuerySchema.parse({ start_date: '2026-12-28', end_date: '2026-12-28', limit: 999 }));
});

test('assertValidDateWindow rejects inverted or >120 day ranges', () => {
  assert.doesNotThrow(() => assertValidDateWindow('2026-11-15', '2026-12-28'));
  assert.throws(() => assertValidDateWindow('2026-12-29', '2026-12-28'));
  assert.throws(() => assertValidDateWindow('2026-01-01', '2026-12-28'));
});

test('triggerIngestSchema validates today, date, and backfill payloads', () => {
  assert.deepEqual(triggerIngestSchema.parse({ action: 'today', force: false }), {
    action: 'today',
    force: false,
  });
  assert.equal(
    triggerIngestSchema.parse({ action: 'date', date: '2026-12-28' }).force,
    true
  );
  assert.throws(() => triggerIngestSchema.parse({ action: 'date' }));
  assert.throws(() => triggerIngestSchema.parse({ action: 'backfill', start_date: '2026-12-01' }));
  assert.equal(
    triggerIngestSchema.parse({
      action: 'backfill',
      start_date: '2026-12-01',
      end_date: '2026-12-28',
    }).action,
    'backfill'
  );
});
