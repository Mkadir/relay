import { BotFilter } from './BotFilter';
import { TagChoice } from './Choice';
import { useEffect, useState, type FormEvent } from 'react';
import { AlertTriangle, Check, Search, Send as SendIcon, X } from 'lucide-react';
import { createRequestId, request, usePolling, type Audience, type BotRow, type Campaign, type TagCount, type UserRow } from './api';
import { Avatar, dateOf, dayLabel, n, personName, StatusBadge, timeOf } from './ui';

const RATE = 25;

export type Picked = { user_id: string; name: string };
export type SendDraft = { bot: string; users: Picked[] };
type Preview = { count: number; audience_version: string };
type Confirmation = { bot: string; audience: Audience; text: string; request_id: string; audience_version: string };

/** Search the chosen bot's users and tick the ones to write to. Blocked users are not offered. */
function UserPicker({ apiKey, bot, picked, setPicked }: { apiKey: string; bot: string; picked: Picked[]; setPicked(next: Picked[]): void }) {
  const [search, setSearch] = useState('');
  const [query, setQuery] = useState('');
  useEffect(() => { const t = window.setTimeout(() => setQuery(search.trim()), 250); return () => window.clearTimeout(t); }, [search]);
  const params = new URLSearchParams({ bot, blocked: 'false', limit: '30', ...(query ? { q: query } : {}) }).toString();
  const found = usePolling(bot ? signal => request<{ total: number; users: UserRow[] }>(apiKey, '/users?' + params, { signal }) : null, [apiKey, params], 60000);
  const ids = new Set(picked.map(p => p.user_id));
  const toggle = (u: UserRow) => setPicked(ids.has(u.user_id) ? picked.filter(p => p.user_id !== u.user_id)
    : [...picked, { user_id: u.user_id, name: personName(u) }]);
  const rows = found.data?.users ?? [];
  const allShown = rows.length > 0 && rows.every(u => ids.has(u.user_id));
  function pickShown() {
    if (allShown) setPicked(picked.filter(p => !rows.some(u => u.user_id === p.user_id)));
    else setPicked([...picked, ...rows.filter(u => !ids.has(u.user_id)).map(u => ({ user_id: u.user_id, name: personName(u) }))]);
  }
  return <div className="picker">
    {picked.length > 0 && <div className="picked">
      {picked.map(p => <span key={p.user_id} className="chip tag"><span title={p.name}>{p.name}</span>
        <button type="button" aria-label={p.name + 'ni olib tashlash'} onClick={() => setPicked(picked.filter(x => x.user_id !== p.user_id))}><X size={11}/></button></span>)}
      <button type="button" className="link-btn" onClick={() => setPicked([])}>tozalash</button>
    </div>}
    <div className="picker-bar">
      <label className="search grow-search"><Search size={15}/>
        <input aria-label="Foydalanuvchi qidirish" placeholder="Ism, @username yoki ID" value={search} onChange={e => setSearch(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter') e.preventDefault(); }}/></label>
      {rows.length > 0 && <button type="button" className="quiet small" onClick={pickShown}>{allShown ? 'Belgini olish' : 'Ko‘rinayotganlarni tanlash'}</button>}
    </div>
    <ul className="picker-list" role="listbox" aria-multiselectable="true" aria-label="Foydalanuvchilar">
      {rows.map(u => {
        const on = ids.has(u.user_id);
        return <li key={u.user_id} role="option" aria-selected={on} className={on ? 'on' : ''} onClick={() => toggle(u)}
          tabIndex={0} onKeyDown={e => {
            if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(u); }
            else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
              e.preventDefault();
              const row = e.key === 'ArrowDown' ? e.currentTarget.nextElementSibling : e.currentTarget.previousElementSibling;
              if (row instanceof HTMLElement) row.focus();
            }
          }}>
          <span className="tick">{on && <Check size={12}/>}</span>
          <Avatar id={u.user_id} name={personName(u)}/>
          <span className="picker-who"><strong>{personName(u)}</strong><small>{u.username ? '@' + u.username : 'ID ' + u.user_id}</small></span>
          {u.tags.slice(0, 2).map(t => <span key={t} className="chip tag">{t}</span>)}
        </li>;
      })}
      {found.data && !rows.length && <li className="muted empty">Mos foydalanuvchi topilmadi.</li>}
      {!found.data && <li className="muted empty">{found.error || 'Yuklanmoqda…'}</li>}
    </ul>
    {found.data && found.data.total > rows.length && <small className="muted">{n(found.data.total)} tadan {rows.length} tasi ko‘rsatilgan — aniqroq qidiring.</small>}
  </div>;
}
type Failure = { user_id: string; error: string; username: string | null; first_name: string | null; last_name: string | null };

function audienceLabel(a: Audience) {
  if (a.kind === 'tag') return 'Teg: ' + a.tag;
  if (a.kind === 'active') return 'Oxirgi ' + a.days + ' kunda faol';
  if (a.kind === 'users') return (a.user_ids?.length ?? 0) + ' ta tanlangan';
  return 'Barcha foydalanuvchilar';
}

const errorText: Record<string, string> = {
  UserIsBlockedError: 'Botni bloklagan', InputUserDeactivatedError: 'Akkaunt o‘chirilgan', UserDeactivatedBanError: 'Akkaunt bloklangan',
  PeerIdInvalidError: 'Foydalanuvchi topilmadi', ChatWriteForbiddenError: 'Yozish taqiqlangan',
};

function CampaignCard({ apiKey, c, cancel }: { apiKey: string; c: Campaign; cancel(id: number): void }) {
  const [failures, setFailures] = useState<Failure[] | null>(null);
  const done = c.sent + c.failed;
  const share = c.total ? Math.round(done / c.total * 100) : 0;
  return <article className="campaign">
    <div className="campaign-head">
      <span className={'kind ' + (c.status === 'running' ? 'violet' : c.status === 'done' ? 'blue' : 'plain')}>
        {c.status === 'running' ? 'Yuborilmoqda' : c.status === 'done' ? 'Yakunlandi' : 'Bekor qilindi'}</span>
      <span className="chip">{c.bot_name}</span>
      <small className="muted num">{dayLabel(dateOf(c.created_at))}, {timeOf(dateOf(c.created_at))}</small>
      {c.status === 'running' && <button className="quiet small push" onClick={() => cancel(c.id)}><X size={13}/> To‘xtatish</button>}
    </div>
    <p className="campaign-text">{c.text}</p>
    <div role="progressbar" aria-label="Yuborish jarayoni" aria-valuenow={share} aria-valuemin={0} aria-valuemax={100} className="progress">
      <i className="ok" style={{ width: (c.total ? c.sent / c.total * 100 : 0) + '%' }}/>
      <i className="bad" style={{ width: (c.total ? c.failed / c.total * 100 : 0) + '%' }}/>
    </div>
    <div className="campaign-stats num">
      <span>{audienceLabel(c.audience)}</span>
      <span className="good-text">Yuborildi {n(c.sent)}</span>
      {c.failed > 0 && <button className="link-btn bad-text" onClick={async () =>
        setFailures(failures ? null : await request<Failure[]>(apiKey, '/broadcasts/' + c.id + '/failures'))}>Xato {n(c.failed)}</button>}
      {c.queued > 0 && <span>Navbatda {n(c.queued)}</span>}
      {c.cancelled_count > 0 && <span className="muted">Bekor {n(c.cancelled_count)}</span>}
      <span className="muted push">{n(done)} / {n(c.total)}</span>
    </div>
    {failures && <ul className="failures">{failures.map(f => <li key={f.user_id}>
      <span>{[f.first_name, f.last_name].filter(Boolean).join(' ') || (f.username ? '@' + f.username : f.user_id)}</span>
      <span className="muted">{errorText[f.error] ?? f.error}</span></li>)}</ul>}
  </article>;
}

export function SendPage({ apiKey, bots, draft, clearDraft }: { apiKey: string; bots: BotRow[]; draft: SendDraft | null; clearDraft(): void }) {
  const [bot, setBot] = useState(draft?.bot ?? '');
  const [kind, setKind] = useState<Audience['kind']>(draft ? 'users' : 'all');
  const [picked, setPicked] = useState<Picked[]>(draft?.users ?? []);
  const [tag, setTag] = useState('');
  const [days, setDays] = useState(30);
  const [text, setText] = useState('');
  const [preview, setPreview] = useState<(Preview & { key: string }) | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const tags = usePolling(signal => request<TagCount[]>(apiKey, '/tags', { signal }), [apiKey], 30000);
  const campaigns = usePolling(signal => request<Campaign[]>(apiKey, '/broadcasts', { signal }), [apiKey], 3000);

  useEffect(() => { if (draft) { setBot(draft.bot); setKind('users'); setPicked(draft.users); } }, [draft]);
  useEffect(() => { if (!bot && bots[0]) setBot(bots[0].id); }, [bots, bot]);
  useEffect(() => { if (!tag && tags.data?.[0]) setTag(tags.data[0].tag); }, [tags.data, tag]);

  const audience: Audience = kind === 'tag' ? { kind, tag } : kind === 'active' ? { kind, days }
    : kind === 'users' ? { kind, user_ids: picked.map(p => p.user_id) } : { kind };
  const key = JSON.stringify({ bot, audience });
  useEffect(() => { setConfirmation(null); setError(''); }, [key, text]);
  useEffect(() => {
    setPreview(null);
    if (!bot || (kind === 'users' && !picked.length)) return;
    const controller = new AbortController();
    const t = window.setTimeout(() => {
      request<Preview>(apiKey, '/broadcasts/preview', { method: 'POST', body: key, signal: controller.signal })
        .then(r => { if (!controller.signal.aborted) setPreview({ ...r, key }); })
        .catch(cause => { if (!controller.signal.aborted) setError((cause as Error).message); });
    }, 250);
    return () => { controller.abort(); window.clearTimeout(t); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [apiKey, key, refresh]);

  const botRow = bots.find(b => b.id === bot);
  const current = preview?.key === key ? preview : null;
  const count = kind === 'users' && !picked.length ? 0 : current?.count ?? null;
  const ready = Boolean(botRow && text.trim() && count && current?.audience_version);
  const confirming = ready && confirmation && confirmation.text === text
    && confirmation.audience_version === current?.audience_version
    && JSON.stringify({ bot: confirmation.bot, audience: confirmation.audience }) === key;

  function ask(event: FormEvent) {
    event.preventDefault();
    if (!busy && ready && current && !confirming) {
      setError('');
      setNotice('');
      setConfirmation({ bot, text, audience, request_id: createRequestId(), audience_version: current.audience_version });
    }
  }

  async function launch() {
    if (!confirming || !confirmation || busy) return;
    setBusy(true);
    setError('');
    try {
      const r = await request<{ id: number; total: number }>(apiKey, '/broadcasts', { method: 'POST', body: JSON.stringify(confirmation) });
      setNotice(n(r.total) + ' ta xabar navbatga qo‘yildi.');
      setText('');
      setConfirmation(null);
      if (draft) clearDraft();
      setPicked([]);
      campaigns.reload();
    } catch (cause) {
      if ((cause as { status?: number }).status === 409) {
        setConfirmation(null);
        setPreview(null);
        setRefresh(n => n + 1);
      }
      setError((cause as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function cancel(id: number) {
    await request(apiKey, '/broadcasts/' + id + '/cancel', { method: 'POST' }).catch(cause => setError((cause as Error).message));
    campaigns.reload();
  }

  return <div className="page">
    <div className="page-head"><div><h1>Yuborish</h1><p>Bot foydalanuvchilariga xabar — Telegram limitiga rioya qilib, navbat orqali</p></div></div>
    <div className="split">
      <form className="card pad-card composer side-wide" onSubmit={ask}>
        <h2>Yangi xabar</h2>
        <label className="field-label" htmlFor="send-bot">Qaysi bot nomidan</label>
        <BotFilter sender label="Qaysi bot nomidan" bots={bots} value={bot} disabled={busy} onChange={setBot}/>
        {botRow && botRow.status !== 'running' && <p className="hint warn-text"><AlertTriangle size={14}/> Bot ishlamayapti ({<StatusBadge status={botRow.status}/>}). Xabarlar u ulanguncha navbatda turadi.</p>}

        <fieldset className="audience" disabled={busy} inert={busy}><legend className="field-label">Kimga</legend>
          <label><input type="radio" name="aud" checked={kind === 'all'} onChange={() => setKind('all')}/> Barcha foydalanuvchilar</label>
          <label><input type="radio" name="aud" checked={kind === 'tag'} disabled={!tags.data?.length} onChange={() => setKind('tag')}/> Teg bo‘yicha</label>
          {kind === 'tag' && <TagChoice required tags={tags.data} value={tag} onChange={setTag}/>}
          <label><input type="radio" name="aud" checked={kind === 'active'} onChange={() => setKind('active')}/> Oxirgi
            <input type="number" aria-label="Kunlar" min={1} max={365} value={days} disabled={kind !== 'active'}
              onChange={e => setDays(Math.max(1, Math.min(365, Number(e.target.value) || 1)))}/> kunda yozganlar</label>
          <label><input type="radio" name="aud" checked={kind === 'users'} onChange={() => setKind('users')}/> Tanlangan foydalanuvchilar
            {picked.length > 0 && <span className="muted num">· {picked.length} ta</span>}</label>
          {kind === 'users' && <UserPicker apiKey={apiKey} bot={bot} picked={picked} setPicked={next => { setPicked(next); if (draft) clearDraft(); }}/>}
        </fieldset>
        <p className="recipients"><strong className="num">{count == null ? '…' : n(count)}</strong> ta qabul qiluvchi
          {kind === 'users' && count != null && picked.length > count && <small className="warn-text"> · {picked.length - count} tasi bu botda yo‘q yoki botni bloklagan</small>}
          <small className="muted"> · botni bloklaganlar chiqarib tashlanadi</small></p>

        <label className="field-label" htmlFor="send-text">Xabar</label>
        <textarea id="send-text" rows={6} disabled={busy} maxLength={4096} value={text} onChange={e => setText(e.target.value)} placeholder="Xabar matni…"/>
        <div className="composer-foot">
          <small className="muted num">{text.length} / 4096{count ? ' · taxminan ' + Math.max(1, Math.ceil(count / RATE)) + ' s (sekundiga ' + RATE + ' ta)' : ''}</small>
          <button className="primary" disabled={!ready || busy || !!confirming}><SendIcon size={15}/> Yuborish</button>
        </div>
        {confirming && <div className="confirm" role="alertdialog" aria-label="Yuborishni tasdiqlash">
          <p><strong className="num">{n(count ?? 0)} ta</strong> foydalanuvchiga <strong>{botRow?.name}</strong> nomidan yuboriladi.
            Yuborilgan xabarni qaytarib bo‘lmaydi.</p>
          <div className="row"><button type="button" className="quiet" disabled={busy} onClick={() => setConfirmation(null)}>Bekor qilish</button>
            <button type="button" className="primary" disabled={busy} onClick={() => void launch()}>{busy ? 'Navbatga qo‘yilmoqda…' : 'Ha, yuborish'}</button></div>
        </div>}
        {error && <p role="alert" className="error">{error}</p>}
        {notice && !error && <p role="status" className="all-good">{notice}</p>}
      </form>

      <section className="card pad-card grow">
        <div className="card-head flush-head"><h2>Yuborishlar</h2><small className="muted">FloodWait kelsa, navbat kutib davom etadi</small></div>
        <div className="campaigns">
          {campaigns.data?.map(c => <CampaignCard key={c.id} apiKey={apiKey} c={c} cancel={id => void cancel(id)}/>)}
          {campaigns.data && !campaigns.data.length && <p className="muted">Hali ommaviy xabar yuborilmagan.</p>}
        </div>
      </section>
    </div>
  </div>;
}
