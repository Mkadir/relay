import { useEffect, useMemo, useState } from 'react';

export type Status = 'starting' | 'running' | 'stopped' | 'error';
export type BotRow = { id: string; name: string; status: Status; last_error: string | null; telegram_id?: string | null };
export type OverviewBot = BotRow & {
  users: number; messages: number; pts: number | null; cursor_updated_at: string | null; gaps: number;
  latency_median: number | null; latency_p95: number | null;
};
export type Overview = {
  range_start: string; range_end: string;
  totals: {
    messages: number; active_users: number; new_users: number; gaps: number; bots: number; running: number;
    latency_median: number | null; latency_p95: number | null; unanswered: number;
  };
  bots: OverviewBot[];
  activity: { hour: string; inn: number; out: number; unknown: number }[];
};
export type Conversation = {
  bot_id: string; bot_name: string; user_id: string; username: string | null; first_name: string | null; last_name: string | null;
  preview: string | null; last_message_at: string; last_direction: 'in' | 'out' | null; last_sender: string | null;
  last_message_id: string; last_media_json: string | null; resolved_at: string | null; open: boolean;
};
export type ConversationPage = { items: Conversation[]; total: number; unanswered: number };
export type Message = {
  resolved: boolean;
  id: number; user_id: string; message_id: string; text: string | null; received_at: string;
  direction: 'in' | 'out' | null; media_type: string | null; sender: string | null; media_json: string | null;
  media_loaded_at: string | null;
};
export type Profile = {
  user_id: string; username: string | null; first_name: string | null; last_name: string | null;
  messages: number; first_seen: string | null; last_seen: string | null;
  bots: { bot_id: string; bot_name: string; messages: number; blocked: boolean }[];
  tags: string[]; note: string; reply_seconds: number | null;
};
export type UserRow = {
  user_id: string; username: string | null; first_name: string | null; last_name: string | null; blocked: boolean;
  messages: number; first_seen: string | null; last_seen: string | null;
  bots: { bot_id: string; bot_name: string; blocked: boolean }[]; tags: string[];
};
export type TagCount = { tag: string; users: number };
export type Audience = { kind: 'all' | 'tag' | 'active' | 'users'; tag?: string; days?: number; user_ids?: string[] };
export type Campaign = {
  id: number; bot_id: string; bot_name: string; text: string; total: number; created_at: string; last_sent_at: string | null;
  sent: number; failed: number; queued: number; cancelled_count: number; status: 'running' | 'done' | 'cancelled'; audience: Audience;
};
export type LogEntry = { id: number; kind: string; detail: string | null; at: string };
export type RelayEvent = {
  source: 'message' | 'update' | 'gap'; id: number; bot_id: string; bot_name: string; kind: string; at: string;
  user_id: string | null; user_name: string | null; username: string | null; text: string | null;
  payload_json: string | null; message_id: string | null; media_type: string | null; media_json: string | null;
  direction: 'in' | 'out' | null; latency: number | null;
};
export type Health = {
  status: Status; last_error: string | null; pts: number | null; cursor_updated_at: string | null; gaps: number; users: number;
  flood_waits: number; last_flood_wait: string | null; interval: number | null; latency_median: number | null;
  latency_p95: number | null; outbox_queued: number;
};
export type Gap = { id: number; scope: string; from_pts: number | null; to_pts: number | null; started_at: string; reason: string; recovered: number };

export type TelegramSettings = { api_id: number | null; api_hash_hint: string | null; source: 'panel' | 'env' | null };
export type Settings = { telegram: TelegramSettings };

/** randomUUID may be unavailable on a LAN over HTTP. */
export function createRequestId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-');
}

export async function request<T>(key: string, path: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch('/api' + path, {
    ...options,
    headers: { Authorization: 'Bearer ' + key, ...(options.body ? { 'Content-Type': 'application/json' } : {}) },
  });
  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    throw Object.assign(new Error(typeof payload?.detail === 'string' ? payload.detail : 'API xatosi (' + response.status + ')'),
      { status: response.status, deliveryFailed: response.headers.get('X-Relay-Delivery') === 'failed' });
  }
  if (payload === null) throw new Error('Serverdan to‘liq javob kelmadi. Qayta urinib ko‘ring.');
  return payload as T;
}

/** Scope data and errors to the inputs that requested them, including on the first render after a switch. */
export function usePolling<T>(load: ((signal: AbortSignal) => Promise<T>) | null, deps: unknown[], ms: number | null = 4000) {
  const scope = useMemo(() => ({}), [...deps, Boolean(load)]);
  const [result, setResult] = useState<{ scope: object; data?: T; error: string; tick: number }>();
  const [tick, setTick] = useState(0);
  const current = result?.scope === scope ? result : undefined;
  useEffect(() => {
    // A paused view still loads a new filter once. Pausing an existing view cancels its timer and fetch.
    if (!load || (ms === null && current?.tick === tick)) return;
    const fetchData = load;
    const controller = new AbortController();
    let timer: number | undefined;
    async function run() {
      try {
        const data = await fetchData(controller.signal);
        if (!controller.signal.aborted) setResult({ scope, data, error: '', tick });
      } catch (cause) {
        if (!controller.signal.aborted) setResult(prev => ({
          scope, data: prev?.scope === scope ? prev.data : undefined, error: (cause as Error).message, tick,
        }));
      } finally {
        if (!controller.signal.aborted && ms !== null) timer = window.setTimeout(run, ms);
      }
    }
    void run();
    return () => { controller.abort(); window.clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scope, tick, ms]);
  return { data: current?.data, error: current?.error ?? '', reload: () => setTick(value => value + 1) };
}
