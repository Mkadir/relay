import { useEffect, useRef, useState, type FormEvent } from 'react';
import { createRoot } from 'react-dom/client';
import { Moon, Sun, Search, Ellipsis, Download, Activity, ArrowRight, Eye, EyeOff, Images, LayoutGrid, LogOut, MessagesSquare, Plus, Send, Settings as SettingsIcon, Users as UsersIcon, X } from 'lucide-react';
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
  return <div className="brand"><svg aria-hidden="true" width="29" height="29" viewBox="0 0 32 32" fill="none">
    <path d="M3 24L12 8h9l-9 16H3Z" fill="currentColor"/>
    <path d="M17 24l5-9 7 9H17Z" fill="currentColor"/>
  </svg>Relay</div>;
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
  const [dark, setDark] = useState(document.documentElement.dataset.theme === 'dark');
  const [palette, setPalette] = useState(document.documentElement.dataset.palette ?? 'paper');
  const [more, setMore] = useState(false);
  useEffect(() => {
    const wide = matchMedia('(min-width: 821px)');
    const close = () => setMore(false);
    wide.addEventListener('change', close);
    return () => wide.removeEventListener('change', close);
  }, []);
  const [botQuery, setBotQuery] = useState('');
  const quickFind = useRef<HTMLInputElement>(null);
  useEffect(() => {
    document.documentElement.dataset.palette = palette;
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content',
      palette === 'blue' ? (dark ? '#081d2d' : '#e9f1f6') : palette === 'paper' ? '#14213d' : '#131619');
    document.documentElement.dataset.theme = dark ? 'dark' : 'light';
    try {
      localStorage.setItem('relay.palette.v2', palette);
      localStorage.setItem('relay.mode', dark ? 'dark' : 'light');
    } catch { /* Session only */ }
  }, [palette, dark]);
  useEffect(() => {
    function shortcut(event: KeyboardEvent) {
      if (document.querySelector('dialog[open]')) return;
      if (event.key === 'Escape') setMore(false);
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k' && quickFind.current?.offsetWidth) {
        event.preventDefault();
        quickFind.current.focus();
        quickFind.current.select();
      }
    }
    window.addEventListener('keydown', shortcut);
    return () => window.removeEventListener('keydown', shortcut);
  }, []);
  const work = useRef<HTMLElement>(null);
  useEffect(() => { work.current?.scrollTo(0, 0); }, [page.name]);
  const lastThread = useRef<Thread | null>(null);
  const thread = page.name === 'inbox' ? page.thread ?? null : null;
  useEffect(() => {
    function onNavigate() { setMore(false); showPage(pageFromHash(window.location.hash)); }
    window.addEventListener('hashchange', onNavigate);
    return () => window.removeEventListener('hashchange', onNavigate);
  }, []);
  useEffect(() => { if (page.name === 'inbox') lastThread.current = page.thread ?? null; }, [page]);
  function setPage(next: Page) { setMore(false); window.location.hash = pageHash(next); }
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

  const term = botQuery.trim().toLowerCase();
  const filtered = list.filter(bot => !term || [bot.name, bot.id, bot.telegram_id].some(v => v?.toLowerCase().includes(term)));
  const modeLabel = dark ? 'Och rejim' : 'Qorong‘i rejim';
  const modeButton = (mobile: boolean) => <button className={mobile ? 'mode-toggle' : 'icon mode-toggle'}
    title={modeLabel} aria-label={modeLabel} onClick={() => { setDark(!dark); setMore(false); }}>
    {dark ? <Sun size={18}/> : <Moon size={18}/>}{mobile && modeLabel}
  </button>;
  const themes = (mobile: boolean) => <div className="palette-switch" role="group" aria-label="Ranglar">
    {[['graphite', 'Grafit', 'Light Steel'], ['paper', 'Oltin', 'Black & Gold Elegance'], ['blue', 'Ko‘k', 'Coastal Blues']].map(([id, label, title]) =>
      <button key={id} className={id} title={title} aria-label={label} aria-pressed={palette === id}
        onClick={() => { setPalette(id); setMore(false); }}><i/>{mobile && label}</button>)}
  </div>;

  return <main className="shell">
    <aside className="sidebar">
      <div className="side-brand"><Brand/>{modeButton(false)}</div>
      <nav className="side-nav" aria-label="Asosiy">
        {nav.map(({ key, label, short, Icon }) => <button key={key} aria-current={page.name === key ? 'page' : undefined}
          aria-label={label} className={['users','events','send'].includes(key) ? 'extra-nav' : undefined}
          onClick={() => key === 'inbox' ? openInbox() : setPage({ name: key })}><Icon size={18}/>
          <span className="nav-full" aria-hidden="true">{label}</span><span className="nav-short" aria-hidden="true">{short}</span>
          {key === 'inbox' && unanswered > 0 && <span className="badge" aria-label={unanswered + ' ta javobsiz'}>{unanswered > 99 ? '99+' : unanswered}</span>}</button>)}
        <button className="mobile-more" aria-label="Yana" aria-expanded={more} aria-controls="more-menu" onClick={() => setMore(!more)}
          aria-current={['users','events','send','settings'].includes(page.name) ? 'page' : undefined}><Ellipsis size={19}/>Yana</button>
      </nav>
      {more && <div className="mobile-popover">
        <button className="menu-shade" aria-label="Yopish" onClick={() => setMore(false)}/>
        <div id="more-menu">
          {nav.slice(4).map(({key,label,Icon}) => <button key={key} onClick={() => setPage({name:key})}><Icon size={18}/>{label}</button>)}
          <button onClick={() => setPage({name:'settings'})}><SettingsIcon size={18}/>Sozlamalar</button>
          {modeButton(true)}
          {themes(true)}
          <button onClick={logout}><LogOut size={18}/>Chiqish</button>
        </div>
      </div>}
      <div className="side-head"><h2>Botlar <span>{list.length}</span></h2><button className="icon" aria-label="Bot qo‘shish" onClick={openAdd}><Plus size={16}/></button></div>
      <div className="side-search"><Search size={14}/>
        <input ref={quickFind} aria-label="Botlar orasidan qidirish" placeholder="Bot nomi yoki ID" value={botQuery}
          onChange={e => setBotQuery(e.target.value)} onKeyDown={e => {
            if (e.key === 'Escape') { setBotQuery(''); e.currentTarget.blur(); }
            if (e.key === 'Enter' && filtered.length) setPage({name:'bot', id:filtered[0].id});
          }}/>
        {botQuery ? <button className="icon" aria-label="Qidiruvni tozalash" onClick={() => setBotQuery('')}><X size={14}/></button>
          : <kbd>{navigator.platform.includes('Mac') ? '⌘K' : 'Ctrl K'}</kbd>}
      </div>
      <div className="side-bots">
        {term && list.length > 0 && !filtered.length && <p className="side-empty">Bot topilmadi</p>}
        {filtered.map(bot => <button key={bot.id} aria-current={page.name === 'bot' && page.id === bot.id ? 'page' : undefined}
          title={bot.name + ' — ' + statusLabel[bot.status]} aria-label={bot.name + ', ' + statusLabel[bot.status]}
          onClick={() => setPage({ name: 'bot', id: bot.id })}><i className={'dot ' + bot.status}/><span>{bot.name}</span></button>)}
        {bots.data && !list.length && <p className="side-empty">Hali bot qo‘shilmagan. Yuqoridagi + tugmasi orqali ulang.</p>}
      </div>
      <div className="desktop-palette"><span>Ranglar</span>{themes(false)}</div>
      <div className="admin-block"><span className="avatar a2" aria-hidden="true">A</span>
        <span><strong>Admin</strong><small>Egasi</small></span>
        <button className="icon" aria-label="Sozlamalar" title="Sozlamalar" aria-current={page.name === 'settings' ? 'page' : undefined}
          onClick={() => setPage({ name: 'settings' })}><SettingsIcon size={16}/></button>
        <button className="icon" aria-label="Chiqish" title="Chiqish" onClick={logout}><LogOut size={16}/></button></div>
    </aside>

    <section ref={work} inert={more} className={'work' + (page.name === 'inbox' ? ' flush' : '')}>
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
