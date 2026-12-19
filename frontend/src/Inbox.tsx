import { Fragment, useEffect, useRef, useState, type FormEvent } from 'react';
import { ArrowLeft, Check, MessageCircle, RotateCcw, Search, Send } from 'lucide-react';
import { createRequestId, request, usePolling, type BotRow, type Conversation, type ConversationPage, type Message, type Profile } from './api';
import { Avatar, dateOf, dayLabel, fullDate, n, Pager, personName, shortWhen, SkeletonRows, timeOf, toast } from './ui';
import { MessageAttachment, mediaLabel, parseMedia, serviceLabel } from './Media';
import type { Thread } from './navigation';
export type { Thread } from './navigation';
import { NoteEditor, TagEditor } from './ProfileTools';
import { pageParams } from './pages';
import { useHistoryFeed } from './useHistoryFeed';
import { replyTime } from './Users';

/** A list preview: the text, or a readable label when the message is only media. */
export function previewOf(text: string | null, mediaJson: string | null) {
  if (text && !text.startsWith('MessageMedia') && text !== 'service') return text;
  return mediaLabel(parseMedia(mediaJson), text);
}

/** Telegram bitta xabarga ruxsat beradigan belgilar soni. */
const LIMIT = 4096;
const PAGE = 100;

type Props = { apiKey: string; bots: BotRow[]; thread: Thread | null; setThread(thread: Thread | null): void; changed?(): void };

function senderLabel(message: Message) {
  if (message.direction !== 'out') return '';
  return message.sender === 'admin' ? 'Admin' : 'Bot';
}

export function Inbox({ apiKey, bots, thread, setThread, changed }: Props) {
  const [bot, setBot] = useState('');
  const [filter, setFilter] = useState<'all' | 'unanswered' | 'media'>('all');
  const [search, setSearch] = useState('');
  const [query, setQuery] = useState('');
  const [offset, setOffset] = useState(0);
  const searchField = useRef<HTMLInputElement>(null);
  useEffect(() => { const t = window.setTimeout(() => setQuery(search.trim()), 250); return () => window.clearTimeout(t); }, [search]);
  useEffect(() => {
    function focusSearch(event: KeyboardEvent) {
      if (event.key !== '/' || event.ctrlKey || event.metaKey || event.altKey) return;
      if (event.target instanceof HTMLElement && event.target.closest('input, textarea, select, dialog')) return;
      event.preventDefault();
      searchField.current?.focus();
    }
    window.addEventListener('keydown', focusSearch);
    return () => window.removeEventListener('keydown', focusSearch);
  }, []);

  const filters = new URLSearchParams({ paged: 'true', filter, ...(bot ? { bot } : {}), ...(query ? { q: query } : {}) }).toString();
  useEffect(() => { setOffset(0); }, [filters]);
  const params = pageParams(filters, offset, PAGE);
  const list = usePolling(signal => request<ConversationPage>(apiKey, '/conversations?' + params, { signal }), [apiKey, params], 4000);
  const unanswered = list.data?.unanswered ?? 0;
  const convo = list.data?.items.find(item => item.bot_id === thread?.bot && item.user_id === thread?.user);

  return <div className={'inbox' + (thread ? ' open' : '')}>
    <section className="threads" aria-label="Suhbatlar ro‘yxati">
      <div className="threads-head">
        <h1>Suhbatlar</h1>
        <label className="select-wrap"><span className="sr-only">Bot</span>
          <select value={bot} onChange={e => setBot(e.target.value)}>
            <option value="">Barcha botlar</option>
            {bots.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select></label>
      </div>
      <label className="search"><Search size={15}/>
        <input ref={searchField} aria-label="Suhbatlarni qidirish" placeholder="Ism, @username yoki ID" value={search} onChange={e => setSearch(e.target.value)}/>
        <kbd aria-hidden="true">/</kbd></label>
      <div role="group" aria-label="Filtr" className="chips">
        <button aria-pressed={filter === 'all'} onClick={() => setFilter('all')}>Hammasi</button>
        <button aria-pressed={filter === 'unanswered'} onClick={() => setFilter('unanswered')}>Javobsiz{unanswered ? ' · ' + unanswered : ''}</button>
        <button aria-pressed={filter === 'media'} onClick={() => setFilter('media')}>Media</button>
      </div>
      {list.error && <p role="alert" className="error slim">{list.error}</p>}
      <div className="thread-list" key={params}>
        {!list.data && !list.error && <SkeletonRows rows={7}/>}
        {list.data?.items.map(item => {
          const active = item.bot_id === thread?.bot && item.user_id === thread?.user;
          const prefix = item.last_direction === 'out' ? (item.last_sender === 'admin' ? 'Siz: ' : 'Bot: ') : '';
          return <button key={item.bot_id + '/' + item.user_id} className={'thread' + (active ? ' active' : '')} aria-current={active || undefined}
            onClick={() => setThread({ bot: item.bot_id, user: item.user_id })}>
            <Avatar id={item.user_id} name={personName(item)}/>
            <span className="thread-text">
              <span className="row"><strong>{personName(item)}</strong><time className="num">{shortWhen(item.last_message_at)}</time></span>
              <span className="row"><small className={item.open ? 'fresh' : ''}>{prefix}{item.preview ? previewOf(item.preview, item.last_media_json) : '(bo‘sh xabar)'}</small>
                {item.open ? <i className="unread" aria-label="Javobsiz"/>
                : item.resolved_at && item.last_direction === 'in' ? <Check size={13} className="good-text" aria-label="Hal qilindi"/> : null}</span>
              {bots.length > 1 && <span className="row"><span className="chip">{item.bot_name}</span></span>}
            </span>
          </button>;
        })}
        {list.data && !list.data.items.length && <p className="muted pad">{query || filter !== 'all' ? 'Mos suhbat topilmadi.' : 'Botlarga yozilgan xabarlar shu yerda ko‘rinadi.'}</p>}
      </div>
      {list.data && <Pager size={PAGE} offset={offset} total={list.data.total} onChange={setOffset}/>}
    </section>

    {thread ? <Chat key={[thread.bot, thread.user, thread.message].join('/')} apiKey={apiKey} bots={bots} thread={thread}
      setThread={setThread} convo={convo} changed={() => { list.reload(); changed?.(); }}/> : <>
      <section className="chat" aria-label="Suhbat"><div className="chat-empty"><MessageCircle size={28}/><h2>Suhbatni tanlang</h2>
        <p>{unanswered > 0
          ? unanswered + ' ta suhbat javob kutmoqda. Chapdagi “Javobsiz” filtri ularni ajratib ko‘rsatadi.'
          : 'Barcha botlardagi suhbatlar chapda. Qidirish uchun / tugmasini bosing.'}</p></div></section>
      <aside className="profile" aria-label="Foydalanuvchi"><p className="muted pad">Suhbat tanlanganda foydalanuvchi ma’lumotlari shu yerda.</p></aside>
    </>}
  </div>;
}

type ChatProps = Props & { thread: Thread; convo?: Conversation; changed(): void };

function Chat({ apiKey, bots, thread, setThread, convo, changed }: ChatProps) {
  const [notice, setNotice] = useState('');
  const [draft, setDraft] = useState('');
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState('');
  const pending = useRef<{ text: string; request_id: string } | null>(null);
  const history = useRef<HTMLDivElement>(null);
  const selectedMessage = useRef<HTMLDivElement>(null);
  const replyField = useRef<HTMLTextAreaElement>(null);

  // Javob maydoni matn bilan birga o'sadi, lekin cheklangan balandlikkacha.
  useEffect(() => {
    const field = replyField.current;
    if (!field) return;
    field.style.height = 'auto';
    field.style.height = Math.min(field.scrollHeight, 160) + 'px';
  }, [draft]);

  const query = new URLSearchParams({ userId: thread.user, ...(thread.message ? { around: thread.message } : {}) });
  const messages = useHistoryFeed<Message>(apiKey, '/bots/' + encodeURIComponent(thread.bot) + '/messages?' + query,
    60, thread.message ? null : 3000, last => new URLSearchParams({ before: last.message_id }));
  const profile = usePolling(signal => request<Profile>(apiKey, '/users/' + encodeURIComponent(thread.user), { signal }),
    [apiKey, thread.bot, thread.user], 15000);
  const latest = messages.rows[0];
  const ordered = [...messages.rows].reverse();
  useEffect(() => {
    if (!thread.message && !messages.browsing) history.current?.scrollTo(0, history.current.scrollHeight);
  }, [latest?.id, messages.browsing, thread.message]);
  useEffect(() => {
    if (thread.message && messages.loaded) selectedMessage.current?.scrollIntoView({ block: 'center' });
  }, [thread.message, messages.loaded]);
  function showLatest() {
    if (thread.message) setThread({ bot: thread.bot, user: thread.user });
    else messages.latest();
  }

  const botRow = bots.find(item => item.id === thread.bot);
  const online = botRow?.status === 'running';
  const canSend = online && messages.loaded && profile.data?.user_id === thread.user;
  const name = profile.data ? personName(profile.data) : convo ? personName(convo) : thread.user;

  async function resolve(value: boolean) {
    if (!latest) return;
    let failed = false;
    await request(apiKey, '/conversations/' + thread.bot + '/' + thread.user + '/resolve', { method: 'POST', body: JSON.stringify({ resolved: value, message_id: latest.message_id }) })
      .catch(cause => { failed = true; setSendError((cause as Error).message); });
    if (!failed) toast(value ? 'Suhbat hal qilindi' : 'Suhbat qayta ochildi');
    messages.latest();
    changed();
  }

  /** Enter bilan ham, tugma bilan ham chaqiriladi. */
  async function send(event?: FormEvent) {
    event?.preventDefault();
    if (!canSend || !draft.trim() || sending) return;
    if (pending.current?.text !== draft) pending.current = { text: draft, request_id: createRequestId() };
    setSending(true);
    setSendError('');
    try {
      const r = await request<{ queued?: boolean }>(apiKey, '/bots/' + thread.bot + '/send', { method: 'POST', body: JSON.stringify({ userId: thread.user, ...pending.current }) });
      pending.current = null;
      setDraft('');
      setNotice(r.queued ? 'Telegram cheklovi sababli navbatga qo‘yildi — limit ochilishi bilan yuboriladi.' : '');
      if (!r.queued) toast('Xabar yuborildi');
      showLatest();
      changed();
    } catch (cause) {
      // A gateway can return 502 after Relay accepted a reply. Only a confirmed
      // failure from the outbox permits a new send with the same text.
      if ((cause as { deliveryFailed?: boolean }).deliveryFailed) pending.current = null;
      setSendError((cause as Error).message);
    } finally {
      setSending(false);
    }
  }

  return <>
    <section className="chat" aria-label="Suhbat">
      <header className="chat-head">
        <button className="icon back" aria-label="Ro‘yxatga qaytish" onClick={() => setThread(null)}><ArrowLeft size={18}/></button>
        <Avatar id={thread.user} name={name}/>
        <div><strong>{name}</strong><small>{profile.data?.username ? '@' + profile.data.username + ' · ' : ''}{botRow?.name ?? ''} orqali</small></div>
        {!thread.message && latest?.direction === 'in' && (latest.resolved
          ? <button className="quiet small push" onClick={() => void resolve(false)}><RotateCcw size={13}/> Qayta ochish</button>
          : <button className="quiet small push" onClick={() => void resolve(true)}><Check size={14}/> Hal qilindi</button>)}
      </header>
      <div className="history" ref={history}>
        {!messages.loaded && !messages.error && <SkeletonRows rows={4} avatar={false}/>}
        {messages.error && <p role="alert" className="error slim">{messages.error}</p>}
        {messages.hasMore && <button className="quiet older" disabled={messages.loading} onClick={() => void messages.loadOlder()}>
          {messages.loading ? 'Yuklanmoqda…' : 'Eskiroq xabarlar'}</button>}
        {ordered.map((message, index) => {
          const date = dateOf(message.received_at);
          const firstOfDay = !index || dateOf(ordered[index - 1].received_at).toDateString() !== date.toDateString();
          const label = senderLabel(message);
          const media = parseMedia(message.media_json);
          if (media?.type === 'service' || message.media_type === 'service') {
            return <Fragment key={message.id}>
              {firstOfDay && <span className="day">{dayLabel(date)}</span>}
              <p className="service-line">{media ? serviceLabel(media) : 'Xizmat xabari'} · {timeOf(date)}</p>
            </Fragment>;
          }
          return <Fragment key={message.id}>
            {firstOfDay && <span className="day">{dayLabel(date)}</span>}
            <div ref={message.message_id === thread.message ? selectedMessage : undefined}
              aria-current={message.message_id === thread.message ? 'location' : undefined}
              className={'msg ' + (message.direction === 'out' ? 'out ' + (message.sender === 'admin' ? 'admin' : 'bot') : 'in')}>
              {label && <small>{label}</small>}
              <div className={'bubble' + (media ? ' has-media' : '')}>
                {(media || message.media_type) && <MessageAttachment apiKey={apiKey} bot={thread.bot} message={message}/>}
                {message.text ? <p>{message.text}</p> : !message.media_type && <p className="muted">(bo‘sh xabar)</p>}
                <time className="num">{timeOf(date)}</time></div>
            </div>
          </Fragment>;
        })}
        {messages.loaded && !ordered.length && <p className="muted center">Bu suhbatda hali xabar yo‘q.</p>}
      </div>
      {(thread.message || messages.browsing) && <button className="quiet older" onClick={showLatest}>Jonli rejimga qaytish</button>}
      <form className="compose" onSubmit={send}>
        <label htmlFor="reply" className="sr-only">Javob matni</label>
        <textarea id="reply" ref={replyField} rows={1} disabled={!canSend || sending} maxLength={LIMIT} value={draft}
          onChange={e => setDraft(e.target.value)}
          onKeyDown={event => {
            // Enter — yuboradi, Shift+Enter — yangi qator. Hiyerogliflar kiritilayotganda tegmaymiz.
            if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return;
            event.preventDefault();
            void send();
          }}
          placeholder={online ? 'Javob yozing…' : 'Yuborish uchun botni ishga tushiring'}/>
        <button className="primary send" aria-label="Yuborish" disabled={!canSend || sending || !draft.trim()}><Send size={16}/></button>
      </form>
      {sendError ? <p role="alert" className="error slim compose-note">{sendError}</p>
        : notice ? <p role="status" className="compose-note warn-text">{notice}</p>
        : <p className="compose-note">
            {botRow?.name} nomidan yuboriladi
            {/* Yorliq faqat maydon bo'sh turganda — yozayotganda halaqit bermasin. */}
            {online && !draft && <span className="keys"><kbd>Shift</kbd>+<kbd>Enter</kbd> — yangi qator</span>}
            {draft.length > LIMIT - 400 && <span className={'count' + (draft.length > LIMIT - 100 ? ' near' : '')}>{draft.length} / {LIMIT}</span>}
          </p>}
    </section>

    <aside className="profile" aria-label="Foydalanuvchi">
      {profile.data?.user_id === thread.user ? <>
        <div className="who"><Avatar id={thread.user} name={name} size="lg"/><strong>{name}</strong>
          <small className="num">{profile.data.username ? '@' + profile.data.username + ' · ' : ''}ID {profile.data.user_id}</small></div>
        <div className="field"><span className="eyebrow">Qaysi botlarda</span>
          <div className="chips-static">{profile.data.bots.map(item => <button key={item.bot_id}
            className={'chip' + (item.bot_id === thread.bot ? ' current' : '')}
            onClick={() => setThread({ bot: item.bot_id, user: thread.user })}>{item.bot_name} · {n(item.messages)}</button>)}</div></div>
        <dl className="facts">
          <dt>Jami xabarlar</dt><dd className="num">{n(profile.data.messages)}</dd>
          <dt>Birinchi xabar</dt><dd className="num">{profile.data.first_seen ? fullDate(dateOf(profile.data.first_seen)) : '—'}</dd>
          <dt>Oxirgi faollik</dt><dd className="num">{profile.data.last_seen ? dayLabel(dateOf(profile.data.last_seen)) + ', ' + timeOf(dateOf(profile.data.last_seen)) : '—'}</dd>
          <dt>Javob vaqti, median</dt><dd className="num">{replyTime(profile.data.reply_seconds)}</dd>
        </dl>
        <div className="field"><span className="eyebrow">Teglar</span>
          <TagEditor apiKey={apiKey} userId={thread.user} tags={profile.data.tags} changed={profile.reload}/></div>
        <div className="field"><label className="eyebrow" htmlFor={'note-' + thread.user}>Izoh</label>
          <NoteEditor apiKey={apiKey} userId={thread.user} note={profile.data.note}/></div>
      </> : <p className="muted pad">{profile.error || 'Yuklanmoqda…'}</p>}
    </aside>
  </>;
}
