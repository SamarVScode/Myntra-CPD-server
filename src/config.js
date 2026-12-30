import 'dotenv/config';

const parseOrigins = (raw) =>
  (raw || '')
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);

export const config = {
  port: Number(process.env.PORT || 3000),
  nodeEnv: process.env.NODE_ENV || 'development',
  supabaseUrl: (process.env.SUPABASE_URL || '').trim(),
  supabaseServiceKey: (process.env.SUPABASE_SERVICE_KEY || '').trim(),
  allowedOrigins: parseOrigins(process.env.ALLOWED_ORIGINS || 'http://localhost:5173'),
  cacheFlushSecret: (process.env.CACHE_FLUSH_SECRET || '').trim(),
  adminTriggerKey: (process.env.ADMIN_TRIGGER_KEY || '').trim(),
  gasWebappUrl: (process.env.GAS_WEBAPP_URL || '').trim(),
  gasTriggerSecret: (process.env.GAS_TRIGGER_SECRET || '').trim(),
  redisUrl: (process.env.REDIS_URL || '').trim(),
  cacheTtlSeconds: Number(process.env.CACHE_TTL_SECONDS || 21600), // 6 hours
  cacheMaxEntries: Number(process.env.CACHE_MAX_ENTRIES || 300),
  runCheckIntervalMs: Number(process.env.RUN_CHECK_INTERVAL_MS || 300000), // 5 min
};

export function assertRequiredEnv() {
  const missing = [];
  if (!config.supabaseUrl) missing.push('SUPABASE_URL');
  if (!config.supabaseServiceKey) missing.push('SUPABASE_SERVICE_KEY');
  if (missing.length > 0) {
    throw new Error(`Missing required environment variables: ${missing.join(', ')}`);
  }
}
