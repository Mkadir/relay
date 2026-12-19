import { useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { request, usePolling, type Status } from './api';
import { dateOf, fullDate, n, StatusBadge } from './ui';

type Counts = { users: number; messages: number; incoming: number; outgoing: number; files: number;
  pending_details: number; loaded_files: number };
type TableSize = { name: string; rows: number; data_bytes: number | null; index_bytes: number | null; total_bytes: number | null };
type Snapshot = {
  measured_at: string; engine: string; schema: string; database_bytes: number; tables_bytes: number | null; tables: TableSize[];
  totals: Counts & { bots: number; running: number; contacts: number; updates: number; gaps: number };
  bots: (Counts & { id: string; name: string; status: Status })[];
};
type Report = { snapshot: Snapshot | null };

function Size({ value, exact = false }: { value: number | null; exact?: boolean }) {
  if (value === null) return <>—</>;
  const gb = value >= 1e9;
  const size = (value / (gb ? 1e9 : 1e6)).toLocaleString('uz-UZ', { maximumFractionDigits: 3 });
  return <span className="storage-size" title={n(value) + ' bayt'}>{size} {gb ? 'GB' : 'MB'}
    {exact && <small>{n(value)} bayt</small>}</span>;
}

function CountCells({ row }: { row: Counts }) {
  return <>{[row.users, row.messages, row.incoming, row.outgoing, row.messages - row.incoming - row.outgoing, row.files,
    row.loaded_files, row.pending_details].map((value, i) => <td className="num" key={i}>{n(value)}</td>)}</>;
}

export function ArchiveStatistics({ apiKey }: { apiKey: string }) {
  const saved = usePolling(signal => request<Report>(apiKey, '/statistics', { signal }), [apiKey], null);
  const [refreshed, setRefreshed] = useState<Snapshot | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const report = refreshed ?? saved.data?.snapshot;
  const date = report && dateOf(report.measured_at);

  async function refresh() {
    if (busy) return;
    setBusy(true);
    setError('');
    try { setRefreshed((await request<Report>(apiKey, '/statistics/refresh', { method: 'POST' })).snapshot); }
    catch (cause) { setError((cause as Error).message); }
    finally { setBusy(false); }
  }
  return <section className="card archive-statistics" aria-labelledby="archive-title" aria-busy={busy}>
    <header className="card-head"><div><h2 id="archive-title">Arxiv statistikasi</h2>
      {date && <p className="muted">Oxirgi hisob · <time dateTime={report!.measured_at}>{fullDate(date)} · {date.toLocaleTimeString('uz-UZ')}</time></p>}</div>
      <button className="quiet" onClick={() => void refresh()} disabled={busy}><RefreshCw size={15}/>
        {busy ? 'Hisoblanmoqda…' : 'Statistikani yangilash'}
      </button></header>
    {(error || (!refreshed && saved.error)) && <p role="alert" className="error slim">{error || saved.error}</p>}
    {!report && <p className="muted pad" role="status">{busy ? 'Botlar va baza jadvallari hisoblanmoqda…' :
      saved.data ? 'Birinchi hisobotni olish uchun “Statistikani yangilash”ni bosing.' : 'Saqlangan hisobot yuklanmoqda…'}</p>}
    {report && <>
      <dl className="archive-totals">
        <div><dt>Botlar</dt><dd>{n(report.totals.bots)} <small>· {n(report.totals.running)} tasi ishlayapti</small></dd></div>
        <div><dt>Noyob foydalanuvchilar</dt><dd>{n(report.totals.users)}</dd></div>
        <div><dt>Xabarlar</dt><dd>{n(report.totals.messages)}</dd></div>
        <div><dt>Baza hajmi · {report.engine}</dt><dd><Size value={report.database_bytes} exact/></dd></div>
      </dl>
      <div className="scroll-x"><table className="grid-table">
        <caption>Botlar bo‘yicha jami</caption>
        <thead><tr>{['Bot', 'Holat', 'Foydalanuvchilar', 'Xabarlar', 'Kiruvchi', 'Chiquvchi', 'Yo‘nalishi noma’lum',
          'Faylli xabarlar', 'Relay yuklagan', 'Tafsiloti kutilmoqda'].map(label => <th scope="col" key={label}>{label}</th>)}</tr></thead>
        <tbody>{report.bots.map(bot => <tr key={bot.id}><th scope="row">{bot.name}</th>
          <td><StatusBadge status={bot.status}/></td><CountCells row={bot}/></tr>)}</tbody>
        <tfoot><tr><th scope="row" colSpan={2}>Barcha botlar</th><CountCells row={report.totals}/></tr></tfoot>
      </table></div>
      <p className="muted archive-note">Umumiy hisobda har bir Telegram ID bir marta sanaladi. Botlardagi kontaktlar yig‘indisi · {n(report.totals.contacts)}.
        {' '}Telegram yangilanishlari · {n(report.totals.updates)}. Tiklanmagan bo‘shliqlar · {n(report.totals.gaps)}.</p>
      <div className="scroll-x"><table className="grid-table storage-table">
        <caption>Baza jadvallari · {report.schema}</caption>
        <thead><tr><th scope="col">Jadval</th><th scope="col">Qatorlar</th><th scope="col">Ma’lumot</th>
          <th scope="col">Indekslar</th><th scope="col">Jami hajm</th></tr></thead>
        <tbody>{report.tables.map(table => <tr key={table.name}><th scope="row"><code>{table.name}</code></th><td className="num">{n(table.rows)}</td>
          <td><Size value={table.data_bytes}/></td><td><Size value={table.index_bytes}/></td>
          <td><Size value={table.total_bytes} exact/></td></tr>)}</tbody>
        <tfoot><tr><th scope="row" colSpan={4}>Jadvallar va indekslar jami</th><td><Size value={report.tables_bytes} exact/></td></tr></tfoot>
      </table></div>
      {report.tables_bytes === null && <p className="muted archive-note">Bu SQLite yig‘ilishida har bir jadval hajmini o‘lchash uchun dbstat moduli kerak.</p>}
    </>}
  </section>;
}
