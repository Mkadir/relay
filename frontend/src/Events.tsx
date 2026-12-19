import { useEffect, useState } from 'react';
import { Search, X } from 'lucide-react';
import type { BotRow, RelayEvent } from './api';
import { useHistoryFeed } from './useHistoryFeed';
import { dateOf, timeOf, dayLabel, SkeletonRows, toast, useEscape } from './ui';
import { previewOf, type Thread } from './Inbox';
import { seconds } from './Overview';

const kinds: Record<string, { label: string; tone: string }> = {
  message: { label: 'Xabar', tone: 'blue' },
  bot_reply: { label: 'Bot javobi', tone: 'plain' },
  admin_reply: { label: 'Admin javobi', tone: 'violet' },
  gap: { label: 'Bo‘shliq', tone: 'red' },
};

function kindOf(event: RelayEvent) {
  return kinds[event.kind] ?? { label: event.kind.replace(/^Update/, ''), tone: 'amber' };
}

function detail(event: RelayEvent) {
  if (event.payload_json) {
    try { return JSON.stringify(JSON.parse(event.payload_json), null, 2); } catch { return event.payload_json; }
  }
  const { source, bot_name, kind, at, user_id, username, message_id, text, media_type, media_json } = event;
  let media: unknown = null;
  try { media = media_json ? JSON.parse(media_json) : null; } catch { media = media_json; }
  return JSON.stringify({ source, bot: bot_name, kind, at, user_id, username, message_id, text, media_type, media }, null, 2);
}

type Props = { apiKey: string; bots: BotRow[]; openThread(thread: Thread): void };

export function Events({ apiKey, bots, openThread }: Props) {
  const [bot, setBot] = useState('');
  const [kind, setKind] = useState('');
  const [dir, setDir] = useState('');
  const [search, setSearch] = useState('');
  const [query, setQuery] = useState('');
  const [paused, setPaused] = useState(false);
  useEffect(() => { const t = window.setTimeout(() => setQuery(search.trim()), 250); return () => window.clearTimeout(t); }, [search]);
  const [selected, setSelected] = useState<RelayEvent | null>(null);
  const [copied, setCopied] = useState(false);
  const params = new URLSearchParams({ ...(bot ? { bot } : {}), ...(kind ? { kind } : {}), ...(dir ? { dir } : {}), ...(query ? { q: query } : {}) }).toString();
  const feed = useHistoryFeed<RelayEvent>(apiKey, '/events?' + params, 100, paused ? null : 4000,
    last => new URLSearchParams({ before: last.at, before_id: String(last.id), before_source: last.source }));
  const { rows } = feed;
  const live = !paused && !feed.browsing;
  useEffect(() => { setSelected(null); }, [params]);
  useEscape(Boolean(selected), () => setSelected(null));

  async function copy() {
    if (!selected) return;
    await navigator.clipboard.writeText(detail(selected));
    setCopied(true);
    toast('JSON nusxalandi');
    window.setTimeout(() => setCopied(false), 1500);
  }

  return <div className={'events' + (selected ? ' with-drawer' : '')}>
    <div className="page">
      <div className="page-head"><div><h1>Hodisalar</h1><p>Barcha botlardan yig‘ilgan xabarlar, update’lar va bo‘shliqlar</p></div></div>
      <div className="filters">
        <label className="select-wrap"><span className="sr-only">Bot</span>
          <select value={bot} onChange={e => setBot(e.target.value)}>
            <option value="">Bot: hammasi</option>
            {bots.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select></label>
        <label className="select-wrap"><span className="sr-only">Tur</span>
          <select value={kind} onChange={e => setKind(e.target.value)}>
            <option value="">Tur: hammasi</option>
            {Object.entries(kinds).map(([value, item]) => <option key={value} value={value}>{item.label}</option>)}
          </select></label>
        <label className="select-wrap"><span className="sr-only">Yo‘nalish</span>
          <select value={dir} onChange={e => setDir(e.target.value)}>
            <option value="">Yo‘nalish: hammasi</option><option value="in">Kiruvchi</option><option value="out">Chiquvchi</option>
          </select></label>
        <label className="search grow-search"><Search size={15}/>
          <input aria-label="Hodisalarni qidirish" placeholder="Matn, foydalanuvchi yoki ID" value={search} onChange={e => setSearch(e.target.value)}/></label>
        <button className={'live' + (live ? '' : ' paused')} aria-pressed={live}
          onClick={() => { if (feed.browsing) feed.latest(); setPaused(live); }}
          title={live ? 'Jonli yangilanishni to‘xtatish' : 'Jonli yangilanishni yoqish'}><i/>{live ? 'Jonli' : feed.browsing ? 'Jonli rejimga qaytish' : 'To‘xtatilgan'}</button>
      </div>
      {feed.error && <p role="alert" className="error">{feed.error}</p>}
      <div className="card scroll-x">
        <table className="grid-table events-table">
          <thead><tr><th scope="col" style={{ width: '17%' }}>Vaqt</th><th scope="col" style={{ width: '13%' }}>Bot</th><th scope="col" style={{ width: '13%' }}>Tur</th><th scope="col" style={{ width: '19%' }}>Foydalanuvchi</th><th scope="col">Mazmun</th></tr></thead>
          <tbody>{rows.map(event => {
            const date = dateOf(event.at);
            const k = kindOf(event);
            const active = selected?.source === event.source && selected.id === event.id;
            return <tr key={event.source + event.id} className={'clickable' + (active ? ' selected' : '')} onClick={() => setSelected(event)}>
              <td className="num muted">{dayLabel(date) === 'Bugun' ? '' : dayLabel(date) + ' '}{timeOf(date)}</td>
              <td>{event.bot_name}</td>
              <td><span className={'kind ' + k.tone}>{k.label}</span></td>
              <td className={event.user_id ? '' : 'muted'}>{event.user_name || (event.username ? '@' + event.username : event.user_id) || '—'}</td>
              <td className="content">{event.text ? (event.source === 'message' ? previewOf(event.text, event.media_json) : event.text)
                : <span className="muted">{event.source === 'update' ? 'Tafsilot uchun bosing' : '—'}</span>}</td>
            </tr>;
          })}</tbody>
        </table>
        {!feed.loaded && !feed.error && <SkeletonRows rows={9} avatar={false}/>}
        {feed.loaded && !rows.length && <p className="muted pad">
          {bot || kind || dir || query ? 'Bu filtrlarga mos hodisa yo‘q.' : 'Botlardan kelgan har bir update shu yerda ko‘rinadi.'}</p>}
      </div>
      {feed.hasMore && <button className="quiet" disabled={feed.loading} onClick={() => void feed.loadOlder()}>
        {feed.loading ? 'Yuklanmoqda…' : 'Eskiroqlarini yuklash'}</button>}
    </div>

    {selected && <aside className="drawer" aria-label="Hodisa tafsilotlari">
      <div className="drawer-head"><h2>{kindOf(selected).label}</h2>
        <button className="icon" aria-label="Yopish" onClick={() => setSelected(null)}><X size={16}/></button></div>
      <dl className="facts">
        <dt>Bot</dt><dd>{selected.bot_name}</dd>
        <dt>Vaqt</dt><dd className="num">{dayLabel(dateOf(selected.at))}, {timeOf(dateOf(selected.at))}</dd>
        <dt>Manba</dt><dd>{selected.source === 'message' ? 'getDifference · xabar' : selected.source === 'gap' ? 'Bo‘shliq yozuvi' : 'getDifference · update'}</dd>
        {selected.message_id && <><dt>Xabar ID</dt><dd className="num">{selected.message_id}</dd></>}
        {selected.user_id && <><dt>Yuborgan</dt><dd>{selected.direction === 'out' ? (selected.kind === 'admin_reply' ? 'Admin (Relay orqali)' : 'Bot') :
          (selected.user_name || (selected.username ? '@' + selected.username : '')) + ' · ' + selected.user_id}</dd></>}
        {selected.latency != null && <><dt>Yig‘ish kechikishi</dt><dd className="num">{seconds(selected.latency)}</dd></>}
      </dl>
      <pre className="json">{detail(selected)}</pre>
      <div className="drawer-actions">
        {selected.source === 'message' && selected.user_id &&
          <button className="primary" onClick={() => openThread({ bot: selected.bot_id, user: selected.user_id! })}>Suhbatda ochish</button>}
        <button className="quiet" onClick={() => void copy()}>{copied ? 'Nusxalandi' : 'JSON nusxalash'}</button>
      </div>
    </aside>}
  </div>;
}
