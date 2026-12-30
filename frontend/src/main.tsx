import { useEffect, useRef, useState, type FormEvent } from 'react';
import { createRoot } from 'react-dom/client';
import { Download, Activity, ArrowRight, Eye, EyeOff, Images, LayoutGrid, LogOut, MessagesSquare, Plus, Send, Settings as SettingsIcon, Users as UsersIcon, X } from 'lucide-react';
import { request, usePolling, type BotRow, type Settings } from './api';
import { Overview } from './Overview';
import { Inbox, type Thread } from './Inbox';
import { Events } from './Events';
import { BotPage } from './BotPage';
import { Users } from './Users';
import { SendPage, type Picked, type SendDraft } from './Send';
import { SettingsPage } from './Settings';
import { Downloads } from './Downloads';
import { MediaLibrary } from './MediaLibrary';
import { pageFromHash, pageHash, type Page } from './navigation';
import { statusLabel, toast, Toasts } from './ui';
import '@fontsource/ibm-plex-sans/400.css';
import '@fontsource/ibm-plex-sans/500.css';
import '@fontsource/ibm-plex-sans/600.css';
import '@fontsource/ibm-plex-mono/400.css';
import '@fontsource/ibm-plex-mono/500.css';
import './style.css';

function Brand() {
  return <div className="brand"><i aria-hidden="true"><b/><b/><b/></i>Relay</div>;
}

function Login({ onKey }: { onKey(key: string): void }) {
  const [value, setValue] = useState('');
  const [visible, setVisible] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  async function submit(event: FormEvent) {
    event.preventDefault();
    const key = value.trim();
    if (!key) return;
    setBusy(true);
    setError('');
    try {
      await request<BotRow[]>(key, '/bots');
      sessionStorage.setItem('adminKey', key);
      onKey(key);
    } catch (cause) {
      setError((cause as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return <main className="entrance">
    <header className="authbar"><Brand/></header>
    <section className="entry">
      <form onSubmit={submit} className="login">
        <div className="chat-art" aria-hidden="true"><i/><b><span/><span/><span/></b></div>
        <h1>Panelga kirish</h1>
        <p>Barcha Telegram botlaringiz bitta joyda. Davom etish uchun admin kalitini kiriting.</p>
        <label htmlFor="admin-key">Admin kaliti</label>
        <div className="secret">
          <input id="admin-key" type={visible ? 'text' : 'password'} autoComplete="current-password" required placeholder="Kalitingizni kiriting" value={value} onChange={e => setValue(e.target.value)}/>
          <button type="button" className="icon" aria-label={visible ? 'Kalitni yashirish' : 'Kalitni ko‘rsatish'} onClick={() => setVisible(!visible)}>{visible ? <EyeOff/> : <Eye/>}</button>
        </div>
        {error && <p role="alert" className="error">{error}</p>}
        <button className="primary enter" disabled={busy}>{busy ? 'Tekshirilmoqda…' : 'Kirish'}<ArrowRight size={18}/></button>
        <details><summary>Admin kalitini qayerdan olaman?</summary><p>Kalit serverdagi <code>backend/.env</code> faylining <code>ADMIN_API_KEY</code> qatorida saqlanadi.</p></details>
      </form>
    </section>
  </main>;
}

function App() {
  const [apiKey, setApiKey] = useState(() => sessionStorage.getItem('adminKey') ?? '');
  const [page, showPage] = useState<Page>(() => pageFromHash(window.location.hash));
  const lastThread = useRef<Thread | null>(null);
  const thread = page.name === 'inbox' ? page.thread ?? null : null;
  useEffect(() => {
    function onNavigate() { showPage(pageFromHash(window.location.hash)); }
    window.addEventListener('hashchange', onNavigate);
    return () => window.removeEventListener('hashchange', onNavigate);
  }, []);
  useEffect(() => { if (page.name === 'inbox') lastThread.current = page.thread ?? null; }, [page]);
  function setPage(next: Page) { window.location.hash = pageHash(next); }
  function setThread(next: Thread | null) { setPage({ name: 'inbox', thread: next }); }
  function openInbox() { setThread(lastThread.current); }
  const [draft, setDraft] = useState<SendDraft | null>(null);
  const [userQuery, setUserQuery] = useState('');
  const [name, setName] = useState('');
  const [token, setToken] = useState('');
  const [addError, setAddError] = useState('');
  const [adding, setAdding] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const bots = usePolling(apiKey ? signal => request<BotRow[]>(apiKey, '/bots', { signal }) : null, [apiKey], 5000);
  const list = bots.data ?? [];
  const counts = usePolling(apiKey ? signal => request<{ unanswered: number }>(apiKey, '/counts', { signal }) : null, [apiKey], 10000);
  const settings = usePolling(apiKey ? signal => request<Settings>(apiKey, '/settings', { signal }) : null, [apiKey], 60000);
  const keyRejected = bots.error.includes('kaliti');
  useEffect(() => {
    if (keyRejected) { sessionStorage.removeItem('adminKey'); setApiKey(''); }
  }, [keyRejected]);

  if (!apiKey) return <Login onKey={setApiKey}/>;

  function logout() {
    sessionStorage.removeItem('adminKey');
    setApiKey('');
    setPage({ name: 'overview' });
    lastThread.current = null;
  }

  function openAdd() {
    setAddError('');
    dialog.current?.showModal();
  }

  async function addBot(event: FormEvent) {
    event.preventDefault();
    setAdding(true);
    setAddError('');
    try {
      const added = await request<BotRow>(apiKey, '/bots', { method: 'POST', body: JSON.stringify({ name: name.trim(), token: token.trim() }) });
      dialog.current?.close();
      bots.reload();
      setPage({ name: 'bot', id: added.id });
      toast(added.name + ' ulandi');
    } catch (cause) {
      setAddError((cause as Error).message);
    } finally {
      setAdding(false);
    }
  }

  const openThread = (next: Thread) => setThread(next);
  const compose = (bot: string, users: Picked[]) => { setDraft({ bot, users }); setPage({ name: 'send' }); };
  const findUsers = (q: string) => { setUserQuery(q); setPage({ name: 'users' }); };
  const current = page.name === 'bot' ? list.find(bot => bot.id === page.id) : undefined;
  // `short` — telefon ekranidagi pastki navigatsiya uchun.
  const nav = [
    { key: 'overview', label: 'Umumiy ko‘rinish', short: 'Umumiy', Icon: LayoutGrid },
    { key: 'inbox', label: 'Suhbatlar', short: 'Suhbat', Icon: MessagesSquare },
    { key: 'media', label: 'Media fayllar', short: 'Media', Icon: Images },
    { key: 'downloads', label: 'Yuklamalar', short: 'Yuklash', Icon: Download },
    { key: 'users', label: 'Foydalanuvchilar', short: 'Odamlar', Icon: UsersIcon },
    { key: 'events', label: 'Hodisalar', short: 'Hodisa', Icon: Activity },
    { key: 'send', label: 'Yuborish', short: 'Yuborish', Icon: Send },
  ] as const;
  const unanswered = counts.data?.unanswered ?? 0;

  return <main className="shell">
    <aside className="sidebar">
      <div className="side-brand"><Brand/></div>
      <nav className="side-nav" aria-label="Asosiy">
        {nav.map(({ key, label, short, Icon }) => <button key={key} aria-current={page.name === key ? 'page' : undefined}
          aria-label={label} onClick={() => key === 'inbox' ? openInbox() : setPage({ name: key })}><Icon size={18}/>
          <span className="nav-full" aria-hidden="true">{label}</span><span className="nav-short" aria-hidden="true">{short}</span>
          {key === 'inbox' && unanswered > 0 && <span className="badge" aria-label={unanswered + ' ta javobsiz'}>{unanswered > 99 ? '99+' : unanswered}</span>}</button>)}
      </nav>
      <div className="side-head"><h2>Botlar</h2><button className="icon" aria-label="Bot qo‘shish" onClick={openAdd}><Plus size={16}/></button></div>
      <div className="side-bots">
        {list.map(bot => <button key={bot.id} aria-current={page.name === 'bot' && page.id === bot.id ? 'page' : undefined}
          title={bot.name + ' — ' + statusLabel[bot.status]} aria-label={bot.name + ', ' + statusLabel[bot.status]}
          onClick={() => setPage({ name: 'bot', id: bot.id })}><i className={'dot ' + bot.status}/><span>{bot.name}</span></button>)}
        {bots.data && !list.length && <p className="side-empty">Hali bot qo‘shilmagan. Yuqoridagi + tugmasi orqali ulang.</p>}
      </div>
      <div className="admin-block"><span className="avatar a2" aria-hidden="true">AT</span>
        <span><strong>Admin</strong><small>Egasi</small></span>
        <button className="icon" aria-label="Sozlamalar" title="Sozlamalar" aria-current={page.name === 'settings' ? 'page' : undefined}
          onClick={() => setPage({ name: 'settings' })}><SettingsIcon size={16}/></button>
        <button className="icon" aria-label="Chiqish" title="Chiqish" onClick={logout}><LogOut size={16}/></button></div>
    </aside>

    <section className={'work' + (page.name === 'inbox' ? ' flush' : '')}>
      {bots.error && !bots.error.includes('kaliti') && <p role="alert" className="error banner">{bots.error}</p>}
      {settings.data && !settings.data.telegram.source && page.name !== 'settings' && <p role="status" className="error banner">
        <span>Telegram API_ID va API_HASH kiritilmagan — botlar ulana olmaydi.</span>
        <button className="link-btn" onClick={() => setPage({ name: 'settings' })}>Sozlamalarni ochish</button></p>}
      {page.name === 'overview' && <Overview apiKey={apiKey} bots={list} openBot={id => setPage({ name: 'bot', id })} addBot={openAdd}
        search={findUsers} openInbox={openInbox}/>}
      {page.name === 'downloads' && <Downloads apiKey={apiKey} bots={list}/>}
      {page.name === 'media' && <MediaLibrary apiKey={apiKey} bots={list}/>}
      {page.name === 'users' && <Users apiKey={apiKey} bots={list} initialQuery={userQuery} openThread={openThread} compose={compose}/>}
      {page.name === 'send' && <SendPage apiKey={apiKey} bots={list} draft={draft} clearDraft={() => setDraft(null)}/>}
      {page.name === 'inbox' && <Inbox apiKey={apiKey} bots={list} thread={thread} setThread={setThread} changed={counts.reload}/>}
      {page.name === 'settings' && <SettingsPage apiKey={apiKey} changed={() => { bots.reload(); settings.reload(); }}/>}
      {page.name === 'events' && <Events apiKey={apiKey} bots={list} openThread={openThread}/>}
      {page.name === 'bot' && (current
        ? <BotPage key={current.id} apiKey={apiKey} bot={current} changed={bots.reload}/>
        : <p className="muted page">{bots.data ? 'Bot topilmadi.' : 'Yuklanmoqda…'}</p>)}
    </section>

    <dialog ref={dialog} onCancel={e => { if (adding) e.preventDefault(); }} onClose={() => { setToken(''); setName(''); setAddError(''); }}>
      <div className="dialog-head"><h2>Bot ulash</h2><button className="icon" aria-label="Yopish" disabled={adding} onClick={() => dialog.current?.close()}><X size={16}/></button></div>
      <p className="muted">Bot o‘z polling’ida ishlashda davom etadi — Relay faqat o‘qiydi.</p>
      <form onSubmit={addBot}>
        <label htmlFor="bot-name">Bot nomi</label><input id="bot-name" required autoFocus maxLength={100} value={name} onChange={e => setName(e.target.value)}/>
        <label htmlFor="bot-token">BotFather tokeni</label><input id="bot-token" required type="password" autoComplete="off" maxLength={200} value={token} onChange={e => setToken(e.target.value)}/>
        {addError && <p className="error" role="alert">{addError}</p>}
        <button className="primary" disabled={adding}>{adding ? 'Ulanmoqda…' : 'Botni ulash'} <ArrowRight size={16}/></button>
      </form>
    </dialog>
    <Toasts/>
  </main>;
}

createRoot(document.getElementById('root')!).render(<App/>);
