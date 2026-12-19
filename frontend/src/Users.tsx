import { useEffect, useRef, useState } from 'react';
import { MessageCircle, Search, Send, X } from 'lucide-react';
import { request, usePolling, type BotRow, type Profile, type TagCount, type UserRow } from './api';
import { NoteEditor, TagEditor } from './ProfileTools';
import { Avatar, dateOf, dayLabel, fullDate, n, Pager, personName, SkeletonRows, timeOf, useEscape } from './ui';
import { pageParams } from './pages';
import type { Thread } from './Inbox';
import type { Picked } from './Send';

const PAGE = 100;

type Props = {
  apiKey: string; bots: BotRow[]; initialQuery: string;
  openThread(thread: Thread): void; compose(bot: string, users: Picked[]): void;
};

export function Users({ apiKey, bots, initialQuery, openThread, compose }: Props) {
  const [search, setSearch] = useState(initialQuery);
  const [query, setQuery] = useState(initialQuery);
  const [bot, setBot] = useState('');
  const [tag, setTag] = useState('');
  const [state, setState] = useState<'' | 'unblocked' | 'blocked'>('');
  const [offset, setOffset] = useState(0);
  const [picked, setPicked] = useState<Map<string, UserRow>>(new Map());
  const top = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState<string | null>(null);

  useEffect(() => { setSearch(initialQuery); setQuery(initialQuery); }, [initialQuery]);
  useEffect(() => { const t = window.setTimeout(() => setQuery(search.trim()), 250); return () => window.clearTimeout(t); }, [search]);
  useEffect(() => { setOffset(0); setPicked(new Map()); }, [query, bot, tag, state]);
  useEscape(Boolean(open), () => setOpen(null));

  const filters = new URLSearchParams({
    ...(query ? { q: query } : {}), ...(bot ? { bot } : {}), ...(tag ? { tag } : {}),
    ...(state ? { blocked: String(state === 'blocked') } : {}),
  }).toString();
  const params = pageParams(filters, offset, PAGE);
  const page = usePolling(signal => request<{ total: number; users: UserRow[] }>(apiKey, '/users?' + params, { signal }), [apiKey, params], 15000);
  const tags = usePolling(signal => request<TagCount[]>(apiKey, '/tags', { signal }), [apiKey], 30000);
  const profile = usePolling(open ? signal => request<Profile>(apiKey, '/users/' + open, { signal }) : null, [apiKey, open], 30000);

  const rows = page.data?.users ?? [];
  const allPicked = rows.length > 0 && rows.every(r => picked.has(r.user_id));
  function select(users: UserRow[], checked: boolean) {
    setPicked(prev => {
      const next = new Map(prev);
      for (const user of users) {
        if (checked) next.set(user.user_id, user);
        else next.delete(user.user_id);
      }
      return next;
    });
  }
  const pickedRows = [...picked.values()];
  const sendBot = bot || pickedRows.flatMap(user => user.bots).find(item => !item.blocked)?.bot_id || bots[0]?.id || '';
  const sendableProfileBot = profile.data?.bots.find(item => !item.blocked && (!bot || item.bot_id === bot));
  const scope = bot ? bots.find(b => b.id === bot)?.name : 'barcha botlar bo‘yicha';

  return <div ref={top} className={'users' + (open ? ' with-drawer' : '')}>
    <div className="page">
      <div className="page-head">
        <div><h1>Foydalanuvchilar</h1><p>{page.data ? n(page.data.total) + ' ta foydalanuvchi · ' + scope : 'Yuklanmoqda…'}</p></div>
      </div>
      <div className="filters">
        <label className="search grow-search"><Search size={15}/>
          <input aria-label="Foydalanuvchilarni qidirish" placeholder="Ism, @username yoki ID" value={search} onChange={e => setSearch(e.target.value)}/></label>
        <label className="select-wrap"><span className="sr-only">Bot</span>
          <select value={bot} onChange={e => setBot(e.target.value)}>
            <option value="">Bot: hammasi</option>{bots.map(b => <option key={b.id} value={b.id}>{b.name}</option>)}</select></label>
        <label className="select-wrap"><span className="sr-only">Teg</span>
          <select value={tag} onChange={e => setTag(e.target.value)}>
            <option value="">Teg: hammasi</option>{tags.data?.map(t => <option key={t.tag} value={t.tag}>{t.tag} · {t.users}</option>)}</select></label>
        <label className="select-wrap"><span className="sr-only">Holat</span>
          <select value={state} onChange={e => setState(e.target.value as typeof state)}>
            <option value="">Holat: hammasi</option><option value="unblocked">Bot bloklamagan</option><option value="blocked">Botni bloklagan</option></select></label>
      </div>
      {page.error && <p role="alert" className="error">{page.error}</p>}
      {picked.size > 0 && <div className="selection-bar">
        <strong>{picked.size} ta tanlandi</strong>
        <button className="quiet small" onClick={() => setPicked(new Map())}>Bekor qilish</button>
        <button className="primary small-primary" disabled={!sendBot} onClick={() => compose(sendBot, pickedRows.map(r => ({ user_id: r.user_id, name: personName(r) })))}><Send size={14}/> Xabar yuborish</button>
      </div>}
      <div className="card scroll-x">
        <table className="grid-table users-table">
          <thead><tr>
            <th scope="col" style={{ width: '4%' }}><input type="checkbox" aria-label="Joriy sahifadagilarni tanlash" checked={allPicked}
              onChange={e => select(rows, e.target.checked)}/></th>
            <th scope="col" style={{ width: '27%' }}>Foydalanuvchi</th><th scope="col" style={{ width: '19%' }}>Botlar</th>
            <th scope="col" style={{ width: '9%' }}>Xabarlar</th><th scope="col" style={{ width: '13%' }}>Oxirgi faollik</th>
            <th scope="col" style={{ width: '16%' }}>Teglar</th><th scope="col" style={{ width: '12%' }}>Holat</th></tr></thead>
          <tbody>{rows.map(u => <tr key={u.user_id} className={'clickable' + (open === u.user_id ? ' selected' : '')} onClick={() => setOpen(u.user_id)}>
            <td onClick={e => e.stopPropagation()}><input type="checkbox" aria-label={personName(u) + 'ni tanlash'} checked={picked.has(u.user_id)} onChange={e => select([u], e.target.checked)}/></td>
            <th scope="row"><span className="who-cell"><Avatar id={u.user_id} name={personName(u)}/>
              <span><strong>{personName(u)}</strong><small>{u.username ? '@' + u.username : 'ID ' + u.user_id}</small></span></span></th>
            <td><span className="chips-static">{u.bots.map(b => <span key={b.bot_id} className={'chip' + (b.blocked ? ' blocked' : '')}>{b.bot_name}</span>)}</span></td>
            <td className="num">{n(u.messages)}</td>
            <td className="num muted">{u.last_seen ? dayLabel(dateOf(u.last_seen)) + (dayLabel(dateOf(u.last_seen)) === 'Bugun' ? ' ' + timeOf(dateOf(u.last_seen)) : '') : '—'}</td>
            <td>{u.tags.length ? <span className="chips-static">{u.tags.map(t => <span key={t} className="chip tag">{t}</span>)}</span> : <span className="subtle">—</span>}</td>
            <td>{u.blocked ? <span className="state error">Bloklagan</span> : <span className="state running">Bloklamagan</span>}</td>
          </tr>)}</tbody>
        </table>
        {!page.data && <SkeletonRows rows={8}/>}
        {page.data && !rows.length && <p className="muted pad">
          {query || bot || tag || state ? 'Mos foydalanuvchi topilmadi. Filtrlarni kengaytirib ko‘ring.' : 'Botlarga yozgan odamlar shu yerda to‘planadi.'}</p>}
      </div>
      {page.data && <Pager size={PAGE} offset={offset} total={page.data.total}
        onChange={value => { setOffset(value); top.current?.scrollIntoView(); }}/>}
    </div>

    {open && <aside key={open} className="drawer" aria-label="Foydalanuvchi">
      <div className="drawer-head"><h2>Profil</h2><button className="icon" aria-label="Yopish" onClick={() => setOpen(null)}><X size={16}/></button></div>
      {profile.data?.user_id === open ? <>
        <div className="who"><Avatar id={open} name={personName(profile.data)} size="lg"/><strong>{personName(profile.data)}</strong>
          <small className="num">{profile.data.username ? '@' + profile.data.username + ' · ' : ''}ID {profile.data.user_id}</small></div>
        <div className="field"><span className="eyebrow">Qaysi botlarda</span>
          <div className="chips-static">{profile.data.bots.map(b => <button key={b.bot_id} className={'chip' + (b.blocked ? ' blocked' : '')}
            onClick={() => openThread({ bot: b.bot_id, user: open })}>{b.bot_name} · {n(b.messages)}{b.blocked ? ' · bloklagan' : ''}</button>)}</div></div>
        <dl className="facts">
          <dt>Jami xabarlar</dt><dd className="num">{n(profile.data.messages)}</dd>
          <dt>Birinchi xabar</dt><dd className="num">{profile.data.first_seen ? fullDate(dateOf(profile.data.first_seen)) : '—'}</dd>
          <dt>Oxirgi faollik</dt><dd className="num">{profile.data.last_seen ? dayLabel(dateOf(profile.data.last_seen)) + ', ' + timeOf(dateOf(profile.data.last_seen)) : '—'}</dd>
          <dt>Javob vaqti, median</dt><dd className="num">{replyTime(profile.data.reply_seconds)}</dd>
        </dl>
        <div className="field"><span className="eyebrow">Teglar</span>
          <TagEditor apiKey={apiKey} userId={open} tags={profile.data.tags} changed={() => { profile.reload(); tags.reload(); page.reload(); }}/></div>
        <div className="field"><label className="eyebrow" htmlFor={'note-' + open}>Izoh</label>
          <NoteEditor apiKey={apiKey} userId={open} note={profile.data.note}/></div>
        <div className="drawer-actions">
          {profile.data.bots[0] && <button className="primary" onClick={() => openThread({ bot: profile.data!.bots[0].bot_id, user: open })}><MessageCircle size={15}/> Suhbatni ochish</button>}
          {sendableProfileBot && <button className="quiet" onClick={() => compose(sendableProfileBot.bot_id, [{ user_id: open, name: personName(profile.data!) }])}><Send size={14}/> Xabar yuborish</button>}
        </div>
      </> : <p className="muted">{profile.error || 'Yuklanmoqda…'}</p>}
    </aside>}
  </div>;
}

export function replyTime(seconds: number | null) {
  if (seconds == null) return '—';
  if (seconds < 1) return '< 1 s';
  if (seconds < 60) return Math.round(seconds) + ' s';
  if (seconds < 3600) return Math.round(seconds / 60) + ' daq';
  return Math.round(seconds / 3600) + ' soat';  // at most a day: the API ignores slower replies
}
