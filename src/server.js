import express from 'express';
import helmet from 'helmet';
import cors from 'cors';
import compression from 'compression';
import rateLimit from 'express-rate-limit';
import { ZodError } from 'zod';
import { assertRequiredEnv, config } from './config.js';
import { cache } from './cache.js';
import dashboardRoutes from './routes/dashboard.js';
import internalRoutes from './routes/internal.js';

assertRequiredEnv();

const app = express();
app.set('trust proxy', 1); // Render reverse proxy

app.use(helmet());
app.use(compression());
app.use(express.json({ limit: '64kb' }));

// CORS locked to allowed frontend origins
app.use(
  cors({
    origin(origin, cb) {
      // Allow server-to-server probes (GAS keep-warm / curl) with no Origin header
      if (!origin) return cb(null, true);
      if (config.allowedOrigins.includes('*') || config.allowedOrigins.includes(origin)) {
        return cb(null, true);
      }
      return cb(new Error('Origin not allowed by CORS'));
    },
    methods: ['GET', 'POST', 'OPTIONS'],
    allowedHeaders: ['Content-Type', 'X-Cache-Secret', 'X-Admin-Key'],
  })
);

// Rate limiter generous enough for 50+ office users sharing one NAT IP
const limiter = rateLimit({
  windowMs: 60 * 1000,
  max: 300,
  standardHeaders: true,
  legacyHeaders: false,
  skip: (req) => req.path === '/api/health',
});
app.use('/api', limiter);

// Lightweight keep-warm health check (pinged every 5 min by GAS)
app.get('/api/health', (req, res) => {
  res.json({
    ok: true,
    uptimeSec: Math.round(process.uptime()),
    cacheMode: cache.mode,
    cacheVersion: cache.version,
    timestamp: new Date().toISOString(),
  });
});

app.use('/api/dashboard', dashboardRoutes);
app.use('/api/internal', internalRoutes);

app.use((req, res) => {
  res.status(404).json({ error: 'Not found' });
});

// Centralized error handler
app.use((err, req, res, next) => {
  if (err instanceof ZodError) {
    return res.status(400).json({
      error: 'Invalid query parameters',
      details: err.errors.map((e) => ({ field: e.path.join('.'), message: e.message })),
    });
  }
  const status = err.status || (err.message === 'Origin not allowed by CORS' ? 403 : 500);
  if (status >= 500) {
    console.error('[api] Server error:', err.message);
  }
  return res.status(status).json({
    error: status >= 500 ? 'Internal server error' : err.message,
  });
});

const server = app.listen(config.port, () => {
  console.log(`[api] CPD Breach API listening on port ${config.port} (${config.nodeEnv})`);
});

process.on('SIGTERM', () => {
  console.log('[api] SIGTERM received, closing server...');
  server.close(() => process.exit(0));
});
