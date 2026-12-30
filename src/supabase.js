import { createClient } from '@supabase/supabase-js';
import { config } from './config.js';

let _client = null;

export function getSupabase() {
  if (!_client) {
    _client = createClient(config.supabaseUrl, config.supabaseServiceKey, {
      auth: {
        persistSession: false,
        autoRefreshToken: false,
      },
    });
  }
  return _client;
}

export async function callRpc(name, params = {}) {
  const supabase = getSupabase();
  const { data, error } = await supabase.rpc(name, params);
  if (error) {
    const err = new Error(`RPC ${name} failed: ${error.message}`);
    err.status = 502;
    err.code = error.code;
    throw err;
  }
  return data;
}
