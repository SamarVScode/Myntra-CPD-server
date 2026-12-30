import { Router } from 'express';
import { cache } from '../cache.js';
import { callRpc } from '../supabase.js';
import {
  baseFilterSchema,
  dateRangeSchema,
  hubQuerySchema,
  assertValidDateWindow,
  toRpcFilterParams,
} from '../validate.js';

const router = Router();

const asyncRoute = (fn) => (req, res, next) => {
  Promise.resolve(fn(req, res, next)).catch(next);
};

async function withCache(req, res, prefix, keyParams, fetcher) {
  await cache.ensureFresh(() => callRpc('get_latest_run_id'));
  const key = cache.makeKey(prefix, keyParams);
  const cached = await cache.get(key);
  if (cached !== undefined) {
    res.set('X-Cache', 'HIT');
    res.set('Cache-Control', 'public, max-age=120');
    return res.json(cached);
  }
  const data = await fetcher();
  await cache.set(key, data);
  res.set('X-Cache', 'MISS');
  res.set('Cache-Control', 'public, max-age=120');
  return res.json(data);
}

router.get('/meta', asyncRoute(async (req, res) => {
  return withCache(req, res, 'meta', {}, () => callRpc('get_meta_summary'));
}));

router.get('/filters', asyncRoute(async (req, res) => {
  return withCache(req, res, 'filters', {}, () => callRpc('get_filter_options'));
}));

router.get('/kpis', asyncRoute(async (req, res) => {
  const parsed = baseFilterSchema.parse(req.query);
  const rpcParams = toRpcFilterParams(parsed);
  return withCache(req, res, 'kpis', parsed, () => callRpc('get_kpi_summary', rpcParams));
}));

router.get('/trend', asyncRoute(async (req, res) => {
  const parsed = baseFilterSchema.parse(req.query);
  const rpcParams = toRpcFilterParams(parsed);
  return withCache(req, res, 'trend', parsed, () => callRpc('get_daily_trend', rpcParams));
}));

router.get('/hubs', asyncRoute(async (req, res) => {
  const parsed = hubQuerySchema.parse(req.query);
  const rpcParams = {
    ...toRpcFilterParams(parsed),
    p_group_by: parsed.group_by,
    p_search: parsed.search || null,
    p_sort_dir: parsed.sort_dir,
    p_limit: parsed.limit,
    p_offset: parsed.offset,
  };
  return withCache(req, res, 'hubs', parsed, () => callRpc('get_hub_breakdown', rpcParams));
}));

router.get('/statuses', asyncRoute(async (req, res) => {
  const parsed = baseFilterSchema.parse(req.query);
  const rpcParams = toRpcFilterParams(parsed);
  return withCache(req, res, 'statuses', parsed, () => callRpc('get_status_breakdown', rpcParams));
}));

router.get('/status-trend', asyncRoute(async (req, res) => {
  const parsed = baseFilterSchema.parse(req.query);
  const rpcParams = toRpcFilterParams(parsed);
  return withCache(req, res, 'status-trend', parsed, () => callRpc('get_status_trend', rpcParams));
}));

router.get('/unmapped', asyncRoute(async (req, res) => {
  const parsed = dateRangeSchema.parse(req.query);
  assertValidDateWindow(parsed.start_date, parsed.end_date);
  return withCache(req, res, 'unmapped', parsed, () =>
    callRpc('get_unmapped_dcs', {
      p_start_date: parsed.start_date,
      p_end_date: parsed.end_date,
    })
  );
}));

export default router;
