import { Choice } from './Choice';
import { BotFilter } from './BotFilter';
import { useState } from 'react';
import { ArrowDownLeft, ArrowUpRight, ChevronLeft, ChevronRight, MessageCircle, RefreshCw, Files, Image, Film, Headphones, FileText, Sticker, Clock } from 'lucide-react';
import { request, usePolling, type BotRow, type Message } from './api';
import { MessageAttachment } from './Media';
import { pageHash } from './navigation';
import { dateOf, fullDate, personName, timeOf } from './ui';

type Attachment = Omit<Message, 'resolved' | 'sender'> & {
  bot_id: string; bot_name: string; first_name: string | null; last_name: string | null; username: string | null;
};
type MediaPage = { items: Attachment[]; next_before: number | null };
const kinds = [
  { id: '', name: 'Barcha fayl turlari' }, { id: 'photo', name: 'Rasmlar', icon: Image },
  { id: 'video', name: 'Videolar va GIF', icon: Film }, { id: 'audio', name: 'Audio va ovozli xabarlar', icon: Headphones },
  { id: 'document', name: 'Hujjatlar', icon: FileText }, { id: 'sticker', name: 'Stikerlar', icon: Sticker },
  { id: 'pending', name: 'Tafsiloti kutilayotganlar', icon: Clock },
];

export function MediaLibrary({ apiKey, bots }: { apiKey: string; bots: BotRow[] }) {
  const [bot, setBot] = useState('');
  const [kind, setKind] = useState('');
  const [loaded, setLoaded] = useState(false);
  const [cursors, setCursors] = useState<number[]>([]);
  const before = cursors[cursors.length - 1];
  const params = new URLSearchParams({ ...(bot && { bot }), ...(kind && { kind }), ...(loaded && { loaded: 'true' }),
    ...(before && { before: String(before) }) });
  const path = '/media?' + params;
  const page = usePolling(signal => request<MediaPage>(apiKey, path, { signal }), [apiKey, path], null);
  const next = page.data?.next_before;
  function refresh() { if (before) setCursors([]); else page.reload(); }
  return <section className="page library">
    <header className="page-head"><div><h1>Media fayllar</h1><p>Oxirgi arxivlangan fayllar birinchi ko‘rsatiladi.</p></div>
      <button className="quiet" onClick={refresh}><RefreshCw size={15}/> Yangilash</button></header>
    <div className="topbar">
      <BotFilter bots={bots} label="Media fayllar boti" value={bot} onChange={id => { setBot(id); setCursors([]); }}/>
      <Choice label="Fayl turi" icon={Files} value={kind} onChange={id => { setKind(id); setCursors([]); }}
        reset="Fayl turini tozalash" items={kinds}/>
      <label className="library-loaded"><input type="checkbox" checked={loaded}
        onChange={e => { setLoaded(e.target.checked); setCursors([]); }}/> Faqat Relay yuklaganlar</label>
    </div>
    {page.error && <p role="alert" className="error">{page.error}</p>}
    {!page.data && !page.error && <p className="muted" role="status">Fayllar ro‘yxati yuklanmoqda…</p>}
    {page.data && !page.data.items.length && <p className="muted">Bu tanlovda fayl topilmadi.</p>}
    <div className="library-grid">{page.data?.items.map(file => {
      const date = file.received_at && dateOf(file.received_at);
      return <article className="card library-item" key={file.id}>
        <header><strong>{file.bot_name}</strong><span>{file.direction === 'out' ? <ArrowUpRight size={14} aria-label="Chiquvchi"/> :
          file.direction === 'in' ? <ArrowDownLeft size={14} aria-label="Kiruvchi"/> : null}{personName(file)}</span></header>
        <MessageAttachment apiKey={apiKey} bot={file.bot_id} message={file}/>
        {file.text && <p className="library-caption">{file.text}</p>}
        <footer><time>{date ? fullDate(date) + ' · ' + timeOf(date) : '—'}</time>
          <a href={pageHash({ name: 'inbox', thread: { bot: file.bot_id, user: file.user_id, message: file.message_id } })}>
            <MessageCircle size={14}/> Xabarni chatda ochish</a></footer>
      </article>;
    })}</div>
    {(before || next) && <nav className="pager" aria-label="Media sahifalari">
      <button className="quiet small" disabled={!before} onClick={() => setCursors(prev => prev.slice(0, -1))}><ChevronLeft size={15}/> Oldingi</button>
      <span>{cursors.length + 1}-sahifa</span>
      <button className="quiet small" disabled={!next} onClick={() => next && setCursors(prev => [...prev, next])}>Keyingi <ChevronRight size={15}/></button>
    </nav>}
  </section>;
}
