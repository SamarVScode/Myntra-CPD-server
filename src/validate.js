import { z } from 'zod';

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;

const parseCsvArray = (val) => {
  if (!val) return null;
  const arr = String(val)
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);
  return arr.length > 0 ? arr : null;
};

export const baseFilterSchema = z.object({
  start_date: z.string().regex(ISO_DATE, 'start_date must be YYYY-MM-DD'),
  end_date: z.string().regex(ISO_DATE, 'end_date must be YYYY-MM-DD'),
  zones: z.string().optional().transform(parseCsvArray),
  mensa_cls: z.string().optional().transform(parseCsvArray),
  mensa_als: z.string().optional().transform(parseCsvArray),
  source_dcs: z.string().optional().transform(parseCsvArray),
  dc_codes: z.string().optional().transform(parseCsvArray),
  statuses: z.string().optional().transform(parseCsvArray),
});

export const hubQuerySchema = baseFilterSchema.extend({
  group_by: z.enum(['zone', 'mensa_cl', 'mensa_al', 'source_dc', 'dc_code']).default('dc_code'),
  search: z.string().max(100).optional(),
  sort_dir: z.enum(['asc', 'desc']).default('desc'),
  limit: z.coerce.number().int().min(1).max(500).default(100),
  offset: z.coerce.number().int().min(0).max(10000).default(0),
});

export const dateRangeSchema = z.object({
  start_date: z.string().regex(ISO_DATE, 'start_date must be YYYY-MM-DD'),
  end_date: z.string().regex(ISO_DATE, 'end_date must be YYYY-MM-DD'),
});

export const triggerIngestSchema = z
  .object({
    action: z.enum(['today', 'date', 'backfill']).default('date'),
    date: z.string().regex(ISO_DATE, 'date must be YYYY-MM-DD').optional(),
    start_date: z.string().regex(ISO_DATE, 'start_date must be YYYY-MM-DD').optional(),
    end_date: z.string().regex(ISO_DATE, 'end_date must be YYYY-MM-DD').optional(),
    force: z.boolean().optional().default(true),
  })
  .superRefine((val, ctx) => {
    if (val.action === 'date' && !val.date) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['date'],
        message: 'date is required when action is "date"',
      });
    }
    if (val.action === 'backfill') {
      if (!val.start_date || !val.end_date) {
        ctx.addIssue({
          code: z.ZodIssueCode.custom,
          path: ['start_date'],
          message: 'start_date and end_date are required when action is "backfill"',
        });
      }
    }
  });

export function assertValidDateWindow(startDate, endDate) {
  const s = new Date(startDate + 'T00:00:00Z');
  const e = new Date(endDate + 'T00:00:00Z');
  if (Number.isNaN(s.getTime()) || Number.isNaN(e.getTime())) {
    const err = new Error('Invalid calendar date');
    err.status = 400;
    throw err;
  }
  if (s > e) {
    const err = new Error('start_date must be <= end_date');
    err.status = 400;
    throw err;
  }
  const diffDays = Math.round((e - s) / 86400000) + 1;
  if (diffDays > 120) {
    const err = new Error('Date window cannot exceed 120 days');
    err.status = 400;
    throw err;
  }
}

export function toRpcFilterParams(parsed) {
  assertValidDateWindow(parsed.start_date, parsed.end_date);
  return {
    p_start_date: parsed.start_date,
    p_end_date: parsed.end_date,
    p_zones: parsed.zones,
    p_mensa_cls: parsed.mensa_cls,
    p_mensa_als: parsed.mensa_als,
    p_source_dcs: parsed.source_dcs,
    p_dc_codes: parsed.dc_codes,
    p_statuses: parsed.statuses,
  };
}
