import type { Overview } from './api';

export function pageParams(filters: string, offset: number, limit: number) {
  const params = new URLSearchParams(filters);
  params.set('limit', String(limit));
  params.set('offset', String(offset));
  return params.toString();
}

export function appendOlder<T extends { id: number; source?: string }>(rows: T[], older: T[]) {
  const byId = new Map<string, T>();
  for (const row of [...rows, ...older]) byId.set((row.source ?? '') + ':' + row.id, row);
  return [...byId.values()];
}

/** Bucket boundaries and totals come from the same server clock. */
export function activitySlots(data: Pick<Overview, 'activity' | 'range_start' | 'range_end'>) {
  return data.activity.map((row, i) => ({
    ...row,
    start: i === 0 ? data.range_start : row.hour,
    end: data.activity[i + 1]?.hour ?? data.range_end,
  }));
}
