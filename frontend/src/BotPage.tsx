import { useCallback, useRef, useState, type FormEvent } from 'react';
import { Bot, KeyRound, Play, ShieldCheck, Square, X } from 'lucide-react';
import { request, usePolling, type BotRow, type Gap, type Health, type LogEntry } from './api';
import { seconds } from './Overview';
import { HistoryRestore, type RestoreStatus } from './HistoryRestore';
import { ago, dateOf, dayLabel, n, staleMinutes, StatusBadge, timeOf } from './ui';

type Props = { apiKey: string; bot: BotRow; changed(): void };

const logLabel: Record<string, string> = {
  connected: 'Ulandi', disconnected: 'Aloqa uzildi', error: 'Ulanish xatosi', flood_wait: 'FloodWait', retry: 'Qayta ulanish',
  worker_error: 'Fon vazifasi to‘xtadi',
};

export function BotPage({ apiKey, bot, changed }: Props) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [token, setToken] = useState('');
  const health = usePolling(signal => request<Health>(apiKey, '/bots/' + bot.id + '/health', { signal }), [apiKey, bot.id], 4000);
  const log = usePolling(signal => request<LogEntry[]>(apiKey, '/bots/' + bot.id + '/log', { signal }), [apiKey, bot.id], 10000);
  const tokenDialog = useRef<HTMLDialogElement>(null);
  const gaps = usePolling(signal => request<Gap[]>(apiKey, '/bots/' + bot.id + '/gaps', { signal }), [apiKey, bot.id], 15000);
  const historyPath = '/bots/' + bot.id + '/history';
  const loadRestore = useCallback((signal: AbortSignal) => request<RestoreStatus>(apiKey, historyPath, { signal }), [apiKey, historyPath]);

  const live = ['starting', 'running'].includes(bot.status);
  const h = health.data;
  const stale = bot.status === 'running' && staleMinutes(h?.cursor_updated_at ?? null) > 5;

  async function act(action: () => Promise<unknown>) {
    setBusy(true);
    setError('');
    try { await action(); changed(); health.reload(); }
    catch (cause) { setError((cause as Error).message); }
    finally { setBusy(false); }
  }

  function replaceToken(event: FormEvent) {
    event.preventDefault();
    void act(async () => {
      await request(apiKey, '/bots/' + bot.id + '/token', { method: 'POST', body: JSON.stringify({ token: token.trim() }) });
      setToken('');
      tokenDialog.current?.close();
    });
  }

  return <div className="page">
    <div className="bot-head">
      <span className="bot-mark"><Bot size={24}/></span>
      <div><h1>{bot.name}</h1><p>{bot.telegram_id ? 'ID ' + bot.telegram_id + ' · ' : ''}<StatusBadge status={bot.status}/></p></div>
      <div className="head-actions">
        <button className="quiet" onClick={() => { setError(''); tokenDialog.current?.showModal(); }}><KeyRound size={14}/> Tokenni yangilash</button>
        <button className={live ? 'quiet danger-quiet' : 'primary'} disabled={busy} onClick={() => void act(() => request(apiKey, '/bots/' + bot.id + '/' + (live ? 'stop' : 'start'), { method: 'POST' }))}>
          {live ? <><Square size={13}/> To‘xtatish</> : <><Play size={13}/> Ishga tushirish</>}</button>
      </div>
    </div>

    <div className="guarantee"><ShieldCheck size={18}/>
      <span>Ishlab turgan botingizga tegilmaydi. Relay update’larni faqat tortib oladi va push qabul qilmaydi — botning polling’i hech narsa yo‘qotmaydi.</span></div>

    {(error || bot.last_error) && <p role="alert" className="error">{error || bot.last_error}</p>}

    <div className="tiles">
      <div className="tile"><span>Kursor (pts)</span><strong className="num">{h?.pts != null ? n(h.pts) : '—'}</strong><small>Telegram ketma-ketligidagi o‘rni</small></div>
      <div className={'tile' + (stale ? ' warn' : '')}><span>So‘rov intervali</span>
        <strong className="num">{h?.interval != null ? seconds(Math.round(h.interval * 100) / 100) : bot.status === 'running' ? '…' : '—'}</strong>
        <small>{stale ? 'Kursor yangilanmayapti · ' + ago(h?.cursor_updated_at ?? null) : 'Moslashuvchan · 0,25–30 s · ' + ago(h?.cursor_updated_at ?? null)}</small></div>
      <div className="tile"><span>Kechikish p95, 24 soat</span><strong className="num">{seconds(h?.latency_p95)}</strong>
        <small>{h?.latency_median != null ? 'median · ' + seconds(h.latency_median) : '24 soatda yangi xabar yo‘q'}</small></div>
      <div className={'tile' + (h?.flood_waits ? ' warn' : '')}><span>FloodWait, 24 soat</span><strong className="num">{h?.flood_waits ?? '—'}</strong>
        <small>{h?.last_flood_wait ? 'oxirgisi ' + ago(h.last_flood_wait) : 'Telegram cheklamadi'}{h?.outbox_queued ? ' · navbatda ' + h.outbox_queued : ''}</small></div>
    </div>

    <div className="split">
      <section className="card grow">
        <div className="card-head"><h2>Ma’lumot bo‘shliqlari{h?.gaps ? ' · ' + h.gaps : ''}</h2><small className="muted">Telegram qaytarib bera olmagan oraliqlar</small></div>
        {gaps.data?.length ? <div className="scroll-x"><table className="grid-table">
          <thead><tr><th scope="col" style={{ width: '28%' }}>Qayd etilgan</th><th scope="col">pts oralig‘i</th><th scope="col">Sabab</th><th scope="col">Holat</th></tr></thead>
          <tbody>{gaps.data.map(gap => <tr key={gap.id}>
            <td className="num">{dayLabel(dateOf(gap.started_at))}, {timeOf(dateOf(gap.started_at))}</td>
            <td className="num">{gap.from_pts ?? '?'} – {gap.to_pts ?? '?'}</td>
            <td>{gap.reason}</td>
            <td className={gap.recovered ? 'good-text' : 'bad-text'}>{gap.recovered ? 'Tiklandi' : 'Tiklanmadi'}</td>
          </tr>)}</tbody>
        </table></div> : <p className="muted pad">{gaps.data ? 'Bo‘shliq yo‘q — hamma update yig‘ilgan.' : 'Yuklanmoqda…'}</p>}
      </section>

      <section className="card side pad-card">
        <HistoryRestore key={bot.id} active={bot.status === 'running'} load={loadRestore}
          pause={() => request<RestoreStatus>(apiKey, historyPath + '/pause', { method: 'POST' })}
          start={() => request<RestoreStatus>(apiKey, historyPath, { method: 'POST' })}/>
      </section>
    </div>

    <section className="card">
      <div className="card-head"><h2>Ulanish jurnali</h2><small className="muted">Ulanish, uzilish va FloodWait hodisalari</small></div>
      {log.data?.length ? <ul className="log">{log.data.map(entry => <li key={entry.id}>
        <span className={'log-dot ' + entry.kind}/><span className="num muted">{dayLabel(dateOf(entry.at))}, {timeOf(dateOf(entry.at))}</span>
        <strong>{logLabel[entry.kind] ?? entry.kind}</strong><span className="muted">{entry.detail}</span></li>)}</ul>
        : <p className="muted pad">{log.data ? 'Hali yozuv yo‘q.' : 'Yuklanmoqda…'}</p>}
    </section>

    <dialog ref={tokenDialog} onClose={() => setToken('')}>
      <div className="dialog-head"><h2>Tokenni yangilash</h2><button className="icon" aria-label="Yopish" onClick={() => tokenDialog.current?.close()}><X size={16}/></button></div>
      <form className="token-form" onSubmit={replaceToken}>
        <label htmlFor="replace">Yangi bot tokeni</label>
        <input id="replace" type="password" autoComplete="off" required maxLength={200} value={token} onChange={e => setToken(e.target.value)}/>
        <small className="muted">Faqat shu botning yangi tokeni qabul qilinadi. Bot qayta ulanadi, kursor saqlanadi.</small>
        {error && <p className="error" role="alert">{error}</p>}
        <button className="primary" disabled={busy || !token.trim()}>Saqlash</button>
      </form>
    </dialog>
  </div>;
}
