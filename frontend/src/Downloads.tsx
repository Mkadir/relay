import { BotFilter } from './BotFilter';
import { useState } from 'react';
import { request, usePolling, type BotRow } from './api';

const kinds = { photo: 'Rasm', video: 'Video', audio: 'Audio', voice: 'Ovoz', video_note: 'Videoxabar',
  sticker: 'Stiker', animation: 'Animatsiya', document: 'Hujjat va arxiv' };
type Policy = { excluded: string[]; max_mib: number; paused: boolean; history: boolean; limit: number; weight: number; rate: number; start: number; end: number };
type Item = { id: number; bot_id: string; message_id: string; name?: string; archive_error?: string;
  archive_attempts: number; archive_retry_at: number; archive_priority: number; archive_done: number };
type Status = { filtered: number; policy: Policy; globalPaused: boolean; counts: Record<string, number>; waits: Record<string, number>;
  active: { id: number; bot: string; message: string; bytes: number; started: number; offset?: number; size?: number; recent: boolean }[];
  paused: Item[]; queue: Item[]; done: Item[]; capacity: number; speed: number; disk: number; free: number };

function eta(job: Status['active'][number]) {
  const elapsed = Date.now() / 1000 - job.started;
  const transferred = job.bytes - (job.offset || 0);
  if (!job.size || !transferred || elapsed < 2 || job.bytes >= job.size) return '';
  const seconds = Math.ceil((job.size - job.bytes) * elapsed / transferred);
  return seconds < 60 ? ' · ~' + seconds + ' s' : ' · ~' + Math.ceil(seconds / 60) + ' daq';
}

function bytes(n: number) {
  const i = Math.min(4, Math.max(0, Math.floor(Math.log(n || 1) / Math.log(1024))));
  return (n / 1024 ** i).toFixed(i ? 1 : 0) + ' ' + ['B', 'KiB', 'MiB', 'GiB', 'TiB'][i];
}

export function Downloads({ apiKey, bots }: { apiKey: string; bots: BotRow[] }) {
  const [bot, select] = useState('');
  const [draft, edit] = useState<Policy>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const query = '?bot=' + encodeURIComponent(bot);
  const { data, error: fetchError, reload } = usePolling(signal =>
    request<Status>(apiKey, '/downloads' + query, { signal }), [apiKey, bot], 4000);
  const name = (id: string) => bots.find(b => b.id === id)?.name ?? id;
  const active = data?.active.filter(job => !bot || bot === job.bot) ?? [];
  const pending = Object.entries(data?.counts ?? {}).reduce((n, [id, count]) => n + (!bot || bot === id ? count : 0), 0);
  async function update(path: string, policy?: Policy) {
    setBusy(true);
    setError('');
    try {
      await request(apiKey, '/downloads/' + path, { method: 'POST', body: JSON.stringify(policy) });
      if (policy) edit(undefined);
      reload();
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  function controls(id: number, label: string, paused = false) {
    return <>
      <button className="quiet small" disabled={busy} onClick={() => update(id + (paused ? '/resume' : '/pause'))}>
        {paused ? 'Davom ettirish' : 'Pauza'}</button>
      <button className="quiet small" disabled={busy} onClick={() => {
        if (window.confirm(label + ' yuklamasi bekor qilinsinmi? Qisman yuklangan fayl o‘chadi. Telegram xabari saqlanadi.'))
          void update(id + '/cancel');
      }}>Bekor qilish</button>
    </>;
  }
  return <section className="page transfers">
    <header className="page-head"><div><h1>Yuklamalar</h1>
      <p>Shaxsiy suhbatlardan kelgan fayllar · {data?.globalPaused ? 'Umumiy pauza' : 'Avtomatik rejim'}</p></div>
      <BotFilter bots={bots} value={bot} disabled={busy} counts={data?.counts} onChange={id => { select(id); edit(undefined); setError(''); }}/></header>
    {(error || fetchError) && <p role="alert" className="error">{error || fetchError}</p>}
    {data && <>
      <div className="transfer-stats">
        {Object.entries({'Navbatda': Math.max(0, pending - active.length), 'Yuklanmoqda': active.length,
          'Umumiy tezlik': bytes(data.speed) + '/s', 'Diskda bo‘sh': bytes(data.free)}).map(([label, value]) =>
          <div className="card" key={label}><span className="muted">{label}</span><strong>{value}</strong></div>)}
      </div>
      <div className="card">
        <div className="transfer-row"><b>{bot ? name(bot) : 'Barcha botlar'} · {data.policy.paused ? 'Pauzada' :
          'Umumiy parallel yuklash soni ' + data.capacity}</b>
          <button className="quiet small" disabled={busy || !!draft} onClick={() => update('settings' + query,
            {...data.policy, paused: !data.policy.paused})}>{data.policy.paused ? 'Davom ettirish' : 'Pauza'}</button>
          <button className="quiet small" disabled={busy} onClick={() => edit(draft ? undefined : data.policy)}>
            {draft ? 'Bekor qilish' : 'Sozlash'}</button></div>
        {Object.entries(data.waits).filter(([id]) => !bot || id === bot).map(([id, wait]) =>
          <p key={id}>{name(id)} · Telegram kutish muddati {wait} s</p>)}
        {data.filtered > 0 && <p className="muted">Filtr sababli o‘tkazib yuborilgan fayllar — {data.filtered}</p>}
        {draft && <form onSubmit={e => { e.preventDefault(); update('settings' + query, draft); }}>
          <div className="transfer-stats">
            {([['max_mib','Fayl hajmi (MiB)',0,1000000], ['limit','Parallel limit',0,128], ['rate','Tezlik (MiB/s)',0,100000], ['weight','Ustuvorlik',1,10],
              ['start','Tarix boshlanish soati',0,23], ['end','Tugash soati',0,23]] as const).map(([key,label,min,max]) =>
              (bot || key !== 'weight') && <label key={key}>{label}
                <input type="number" min={min} max={max} step={key === 'rate' ? 0.1 : 1} required
                  value={draft[key]} onChange={e => edit({...draft, [key]: Number(e.target.value)})}/></label>)}
          </div>
          <div className="transfer-row">{Object.entries(kinds).map(([key, label]) =>
            <label key={key}><input type="checkbox" checked={!draft.excluded.includes(key)}
              onChange={e => edit({...draft, excluded: e.target.checked ? draft.excluded.filter(k => k !== key) :
                [...draft.excluded, key]})}/> {label}</label>)}</div>
          <p className="muted">0 — avtomatik parallelizm, cheklanmagan hajm yoki tezlik. Teng soatlar — kun bo‘yi (server vaqti).</p>
          <div className="transfer-row"><label><input type="checkbox" checked={draft.history}
            onChange={e => edit({...draft, history: e.target.checked})}/> Eski fayllarni yuklash</label>
          <button className="primary" disabled={busy}>Saqlash</button></div>
        </form>}
      </div>
      <div className="card"><h2>Faol yuklamalar</h2>
        {!active.length && <p className="muted">Hozir faol yuklama yo‘q.</p>}
        {active.map(job => <div className="transfer-row" key={job.id}>
          <b>{name(job.bot)} · #{job.message}</b><span>{job.recent ? 'Yangi' : 'Tarix'}</span>
          <progress max={job.size || 1} value={job.size ? job.bytes : undefined}/>
          <span>{bytes(job.bytes)} / {job.size ? bytes(job.size) : '…'}{eta(job)}</span>
          {controls(job.id, name(job.bot) + ' #' + job.message)}</div>)}
      </div>
      {!!data.paused?.length && <div className="card"><h2>Pauzadagi fayllar ({data.paused.length})</h2>
        {data.paused.map(r => <div className="transfer-row" key={r.id}>
          <b>{name(r.bot_id)} · {r.name || '#' + r.message_id}</b>
          {controls(r.id, r.name || '#' + r.message_id, true)}
        </div>)}
      </div>}
      {[false,true].map(done => <div className="card" key={String(done)}>
        <h2>{done ? 'Oxirgi 20 ta yuklangan fayl' : 'Navbat boshidagi fayllar'}</h2>
        {!(done ? data.done : data.queue).length && <p className="muted">Fayllar yo‘q.</p>}
        {(done ? data.done : data.queue).map(r => <div className="transfer-row" key={r.id}>
          <b>{name(r.bot_id)} · {r.name || '#' + r.message_id}</b>
          {done ? <span>{new Date(r.archive_done * 1000).toLocaleString()}</span> : <>
            {r.archive_error && <span>{r.archive_error} · {Math.max(0,Math.ceil(r.archive_retry_at-Date.now()/1000))} s</span>}
            <button className="quiet small" disabled={busy || (!!r.archive_priority && !r.archive_error)}
              onClick={() => update(r.id + '/promote')}>{r.archive_error && r.archive_error !== 'FloodWait' ?
                'Qayta urinish' : r.archive_priority ? 'Ustuvor' : 'Oldinga olish'}</button>
            {controls(r.id, r.name || '#' + r.message_id)}</>}
        </div>)}
      </div>)}
    </>}
  </section>;
}
