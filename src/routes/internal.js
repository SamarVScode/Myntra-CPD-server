import crypto from 'node:crypto';
import { Router } from 'express';
import rateLimit from 'express-rate-limit';
import { cache } from '../cache.js';
import { config } from '../config.js';
import { triggerIngestSchema, assertValidDateWindow } from '../validate.js';

const router = Router();

// Strict limiter on manual ingestion so GAS quota can never be abused
const ingestLimiter = rateLimit({
  windowMs: 5 * 60 * 1000,
  max: 6,
  standardHeaders: true,
  legacyHeaders: false,
  message: { error: 'Too many manual ingestion requests. Please wait a few minutes.' },
});

function verifySecret(provided, expected) {
  if (!provided || !expected) return false;
  const a = Buffer.from(provided);
  const b = Buffer.from(expected);
  if (a.length !== b.length) return false;
  return crypto.timingSafeEqual(a, b);
}

function isAuthorizedAdmin(req) {
  const adminKey = req.get('X-Admin-Key') || '';
  const cacheSecret = req.get('X-Cache-Secret') || '';
  if (config.adminTriggerKey && verifySecret(adminKey, config.adminTriggerKey)) {
    return true;
  }
  if (config.cacheFlushSecret && verifySecret(cacheSecret, config.cacheFlushSecret)) {
    return true;
  }
  return false;
}

router.post('/cache-flush', (req, res) => {
  if (!config.cacheFlushSecret) {
    return res.status(503).json({ error: 'CACHE_FLUSH_SECRET is not configured on server' });
  }
  const provided = req.get('X-Cache-Secret') || '';
  if (!verifySecret(provided, config.cacheFlushSecret)) {
    return res.status(401).json({ error: 'Unauthorized' });
  }
  const source = req.body?.source || 'internal';
  const version = cache.flush(source);
  cache.lastRunId = null;
  cache.lastRunCheckAt = 0;
  return res.json({ ok: true, cacheVersion: version });
});

router.get('/cache-stats', (req, res) => {
  if (!config.cacheFlushSecret) {
    return res.status(503).json({ error: 'CACHE_FLUSH_SECRET is not configured on server' });
  }
  const provided = req.get('X-Cache-Secret') || '';
  if (!verifySecret(provided, config.cacheFlushSecret)) {
    return res.status(401).json({ error: 'Unauthorized' });
  }
  return res.json({ ok: true, stats: cache.stats() });
});

/**
 * Manual trigger: Render API -> GAS Web App doPost -> Gmail/GSheet -> Supabase -> Cache Flush
 * Protected by X-Admin-Key (ADMIN_TRIGGER_KEY) or X-Cache-Secret (CACHE_FLUSH_SECRET).
 */
router.post('/trigger-ingest', ingestLimiter, async (req, res, next) => {
  try {
    if (!config.adminTriggerKey && !config.cacheFlushSecret) {
      return res.status(503).json({
        error: 'ADMIN_TRIGGER_KEY is not configured on server',
      });
    }
    if (!isAuthorizedAdmin(req)) {
      return res.status(401).json({ error: 'Invalid admin key' });
    }
    if (!config.gasWebappUrl || !config.gasTriggerSecret) {
      return res.status(503).json({
        error: 'GAS_WEBAPP_URL or GAS_TRIGGER_SECRET is not configured on server',
      });
    }

    const parsed = triggerIngestSchema.parse(req.body || {});
    if (parsed.action === 'backfill') {
      assertValidDateWindow(parsed.start_date, parsed.end_date);
      const days =
        Math.round(
          (new Date(parsed.end_date + 'T00:00:00Z') - new Date(parsed.start_date + 'T00:00:00Z')) /
            86400000
        ) + 1;
      if (days > 60) {
        return res.status(400).json({ error: 'Backfill range cannot exceed 60 days' });
      }
    }

    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 90000); // 90s for large sheet reads

    let gasResp;
    try {
      gasResp = await fetch(config.gasWebappUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ...parsed,
          secret: config.gasTriggerSecret,
        }),
        redirect: 'follow',
        signal: controller.signal,
      });
    } finally {
      clearTimeout(timeout);
    }

    const text = await gasResp.text();
    let payload;
    try {
      payload = JSON.parse(text);
    } catch {
      return res.status(502).json({
        ok: false,
        error: `Unexpected non-JSON response from GAS (HTTP ${gasResp.status}). Verify Web App is deployed with access "Anyone".`,
      });
    }

    if (payload.status === 'success') {
      cache.flush('manual_ingest');
      cache.lastRunId = null;
      cache.lastRunCheckAt = 0;
    }

    const httpStatus = payload.ok
      ? 200
      : payload.status === 'unauthorized'
      ? 502
      : payload.status === 'busy'
      ? 409
      : 422;

    return res.status(httpStatus).json(payload);
  } catch (err) {
    if (err.name === 'AbortError') {
      return res.status(504).json({
        ok: false,
        error: 'GAS ingestion timed out after 90s. Check Sync Health in a moment — it may still finish.',
      });
    }
    return next(err);
  }
});

export default router;
