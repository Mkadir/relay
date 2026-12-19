import { useEffect, useMemo, useRef, useState } from 'react';
import { request, usePolling } from './api';
import { appendOlder } from './pages';

type History<T> = { scope: object; rows: T[]; done: boolean; loading: boolean; error: string };

/** Freeze the current window while browsing older rows. Replacing just the first
 * page on each poll would silently drop records between that page and the next. */
export function useHistoryFeed<T extends { id: number; source?: string }>(
  apiKey: string, path: string, limit: number, interval: number | null, cursor: (last: T) => URLSearchParams,
) {
  const scope = useMemo(() => ({}), [apiKey, path, limit]);
  const [history, setHistory] = useState<History<T>>();
  const snapshot = history?.scope === scope ? history : undefined;
  const url = path + (path.endsWith('?') ? '' : '&') + 'limit=' + limit;
  const feed = usePolling(signal => request<T[]>(apiKey, url, { signal }), [scope], snapshot ? null : interval);
  const pending = useRef<AbortController | null>(null);
  const rows = snapshot?.rows ?? feed.data ?? [];

  function clearPending() {
    pending.current?.abort();
    pending.current = null;
  }
  useEffect(() => clearPending, [scope]);

  async function loadOlder() {
    const last = rows[rows.length - 1];
    if (!last || pending.current || snapshot?.done) return;
    const controller = new AbortController();
    pending.current = controller;
    setHistory({ scope, rows, loading: true, done: false, error: '' });
    try {
      const more = await request<T[]>(apiKey, url + '&' + cursor(last), { signal: controller.signal });
      if (!controller.signal.aborted) setHistory({
        scope, rows: appendOlder(rows, more), loading: false, done: more.length < limit, error: '',
      });
    } catch (cause) {
      if (!controller.signal.aborted) setHistory({ scope, rows, loading: false, done: false, error: (cause as Error).message });
    } finally {
      if (pending.current === controller) pending.current = null;
    }
  }

  function latest() {
    clearPending();
    setHistory(undefined);
    feed.reload();
  }

  return {
    rows, latest, loadOlder, browsing: Boolean(snapshot), loading: Boolean(snapshot?.loading),
    error: snapshot?.error ?? feed.error, loaded: feed.data !== undefined,
    hasMore: snapshot ? !snapshot.done : rows.length === limit,
  };
}
