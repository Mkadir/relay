import { useEffect, useState } from 'react';
import { fullDate, n, timeOf } from './ui';

type AdaptiveStats = {
  batch_size: number;
  interval: number;
  sampling: boolean;
  rates_by_size: Record<string, number>;
  protecting_live: boolean;
  next_request_in: number;
  sample_seconds: number;
  ids_per_hour: number | null;
  messages_per_hour: number | null;
  efficiency: number | null;
  eta_seconds: number | null;
};

type Status = {
  state: 'idle' | 'running' | 'paused' | 'complete' | 'error';
  next_id?: number;
  upper_id?: number;
  added_messages?: number;
  added_users?: number;
  retry_at?: number;
  retry_in?: number;
  skipped_ids?: number;
  skipped_batches?: number;
  last_request_ms?: number | null;
  wait_count?: number;
  wait_seconds?: number;
  last_wait_seconds?: number;
  adaptive?: AdaptiveStats;
  error?: string;
};

function AdaptiveHistory({ stats }: { stats: AdaptiveStats }) {
  const eta = stats.eta_seconds == null ? null : new Date(Date.now() + stats.eta_seconds * 1000);
  return <div className="restore-adaptive">
    <strong>{stats.sampling ? 'Paket hajmi sinovda' : 'Paket hajmi tanlandi'}</strong>
    <dl className="restore-stats num">
      <dt>Paket va tanaffus</dt><dd>{n(stats.batch_size)} ID · {stats.interval.toLocaleString('uz-UZ')} s</dd>
      <dt>Tekshirish tezligi</dt><dd>{stats.ids_per_hour == null ? 'O‘lchanmoqda' : n(stats.ids_per_hour) + ' ID/soat'}</dd>
      <dt>Tiklash tezligi</dt><dd>{stats.messages_per_hour == null ? 'O‘lchanmoqda' : n(stats.messages_per_hour) + ' xabar/soat'}</dd>
      <dt>So‘ralgan ID’lardan tiklandi</dt><dd>{stats.efficiency == null ? '—' : stats.efficiency.toLocaleString('uz-UZ') + '%'}</dd>
      <dt>Taxminiy yakun</dt><dd>{eta ? fullDate(eta) + ', ' + timeOf(eta) : '—'}</dd>
    </dl>
    {stats.sample_seconds >= 60 && <small className="muted">Oxirgi {Math.floor(stats.sample_seconds / 60)} daqiqa asosida</small>}
    {Object.keys(stats.rates_by_size).length > 0 && <details>
      <summary>Paketlar bo‘yicha tezlik</summary>
      <dl className="restore-stats num">
        {Object.entries(stats.rates_by_size).map(([size, rate]) =>
          <div key={size}><dt>{size} ta ID</dt><dd>{n(rate)} ID/soat</dd></div>)}
      </dl>
    </details>}
  </div>;
}

type Props = {
  active: boolean;
  load(signal: AbortSignal): Promise<Status>;
  start(): Promise<Status>;
  pause(): Promise<Status>;
};

export function HistoryRestore({ active, load, start, pause }: Props) {
  const [status, setStatus] = useState<Status>();
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const [remaining, setRemaining] = useState(0);
  useEffect(() => {
    if (pending) return;
    const controller = new AbortController();
    let timer: number;
    async function refresh() {
      try {
        const result = await load(controller.signal);
        if (!controller.signal.aborted) {
          setStatus(result);
          setError('');
        }
      } catch (cause) {
        if (!controller.signal.aborted) setError((cause as Error).message);
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(refresh, 4000);
      }
    }
    void refresh();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [load, pending]);

  async function change(action: () => Promise<Status>) {
    setPending(true);
    try { setStatus(await action()); setError(''); }
    catch (cause) { setError((cause as Error).message); }
    finally { setPending(false); }
  }

  useEffect(() => {
    const delay = Math.max(status?.retry_in ?? (status?.retry_at ?? 0) - Date.now() / 1000,
      status?.adaptive?.next_request_in ?? 0);
    if (!active || status?.state !== 'running' || delay <= 0) {
      setRemaining(0);
      return;
    }
    const until = Date.now() + delay * 1000;
    setRemaining(Math.ceil(delay));
    const timer = window.setInterval(() => {
      const left = Math.max(0, Math.ceil((until - Date.now()) / 1000));
      setRemaining(left);
      if (!left) window.clearInterval(timer);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [active, status]);

  const upper = status?.upper_id ?? 0;
  const checked = upper - (status?.next_id ?? upper);
  const percent = upper ? checked * 100 / upper : 0;
  const waiting = active && status?.state === 'running' && remaining > 0;
  const adaptive = active && status?.state === 'running' ? status.adaptive : undefined;
  return <section className="restore">
    <h2>Suhbat tarixini tiklash</h2>
    <p>Telegram’da saqlangan shaxsiy xabarlar va ularning kontaktlarini shu botga import qiladi.</p>
    {status && status.state !== 'idle' && <>
      <div className="restore-progress num">
        <span>{n(checked)} / {n(upper)} ID</span>
        <strong>{percent.toLocaleString('uz-UZ', { maximumFractionDigits: 3 })}%</strong>
      </div>
      <progress aria-label="Tekshirilgan xabar ID’lari" max={upper} value={checked}/>
      <p role="status">{status.state === 'paused' ? 'Tiklash pauzada.' : status.state === 'complete' ? 'Tiklash yakunlandi.' : status.state === 'error' ? 'Tiklash to‘xtadi.' :
        !active ? 'Bot ishga tushganda davom etadi.' : waiting && (status.retry_in ?? status.retry_at) ? 'Telegram cheklovi tugashi kutilmoqda.' :
        adaptive?.protecting_live ? 'Avval jonli xabarlar olinmoqda.' : 'Tiklanmoqda…'}
        {' '}{n(status.added_users)} ta yangi kontakt, {n(status.added_messages)} ta xabar.</p>
      {waiting && <div className="restore-wait" role="timer">Keyingi so‘rovgacha {n(remaining)} s</div>}
      {adaptive && <AdaptiveHistory stats={adaptive}/>}
      <dl className="restore-stats num">
        {(status.skipped_ids ?? 0) > 0 && <>
          <dt>Bazada bor ID’lar</dt><dd>{n(status.skipped_ids)}</dd>
          <dt>So‘ralmagan to‘liq paketlar</dt><dd>{n(status.skipped_batches)}</dd>
        </>}
        {status.last_request_ms != null && <>
          <dt>Oxirgi Telegram javobi</dt><dd>{n(status.last_request_ms)} ms</dd>
        </>}
        {(status.wait_count ?? 0) > 0 && <>
          <dt>Telegram belgilagan kutish</dt><dd>{n(status.wait_count)} marta · {n(status.wait_seconds)} s</dd>
          <dt>Oxirgi cheklov</dt><dd>{n(status.last_wait_seconds)} s</dd>
        </>}
      </dl>
    </>}
    {(status?.error || error) && <p className="error" role="alert">{error || status?.error}</p>}
    {status?.state === 'running' && <button className="quiet" disabled={pending} onClick={() => change(pause)}>
      Pauzaga qo‘yish
    </button>}
    {status && ['idle', 'paused', 'error'].includes(status.state) && <button className="quiet" disabled={!active || pending} onClick={() => change(start)}>
      {status.state === 'idle' ? 'Tarixni tiklash' : 'Davom ettirish'}
    </button>}
  </section>;
}

export type { Status as RestoreStatus };
