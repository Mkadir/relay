import { useState, type FormEvent } from 'react';
import { AlertTriangle, CheckCircle2, Clock, Plus, Search } from 'lucide-react';
import { request, usePolling, type BotRow, type Overview as Data, type OverviewBot } from './api';
import { ago, dateOf, fullDate, Loading, n, SkeletonTiles, staleMinutes, StatusBadge, timeOf } from './ui';
import { activitySlots } from './pages';
import { ArchiveStatistics } from './ArchiveStatistics';
import { ServerMonitor } from './ServerMonitor';

const ranges = [{ hours: 1, label: '1 soat' }, { hours: 24, label: '24 soat' }, { hours: 168, label: '7 kun' }];

type Alert = { tone: 'danger' | 'warn'; bot: OverviewBot; title: string; body: string };

function alertsFor(bots: OverviewBot[]): Alert[] {
  const list: Alert[] = [];
  for (const bot of bots) {
    if (bot.status === 'error') {
      list.push({ tone: 'danger', bot, title: bot.name + ' — xato', body: bot.last_error || 'Telegram bilan aloqa yo‘q.' });
    } else if (bot.status === 'running' && staleMinutes(bot.cursor_updated_at) > 5) {
      list.push({ tone: 'warn', bot, title: bot.name + ' — yig‘ish to‘xtagan',
        body: 'Kursor ' + ago(bot.cursor_updated_at) + ' yangilangan.' });
    }
    if (bot.gaps > 0) {
      list.push({ tone: 'warn', bot, title: bot.name + ' — ' + bot.gaps + ' ta bo‘shliq',
        body: 'Telegram qaytarib bera olmagan oraliqlar bor.' });
    }
  }
  return list;
}

function buckets(data: Data, hours: number) {
  const slots = activitySlots(data);
  const max = Math.max(1, ...slots.map(slot => slot.inn + slot.out + slot.unknown));
  const label = (at: string) => hours > 24 ? fullDate(dateOf(at)) : timeOf(dateOf(at));
  return { slots, max, label, ticks: [slots[0], slots[Math.floor(slots.length / 2)], slots[slots.length - 1]].filter(Boolean) };
}

export function seconds(value: number | null | undefined) {
  return value == null ? '—' : value.toLocaleString('uz-UZ', { maximumFractionDigits: 1 }).replace('.', ',') + ' s';
}

type Props = {
  apiKey: string; bots: BotRow[]; openBot(id: string): void; addBot(): void;
  search(q: string): void; openInbox(): void;
};

export function Overview({ apiKey, bots, openBot, addBot, search, openInbox }: Props) {
  const [hours, setHours] = useState(24);
  const [scope, setScope] = useState('');
  const [query, setQuery] = useState('');
  const path = '/overview?hours=' + hours + (scope ? '&bot=' + encodeURIComponent(scope) : '');
  const { data, error } = usePolling(signal => request<Data>(apiKey, path, { signal }), [apiKey, path], 5000);
  const find = (event: FormEvent) => { event.preventDefault(); if (query.trim()) search(query.trim()); };
  const range = ranges.find(item => item.hours === hours)!.label;
  const alerts = data ? alertsFor(data.bots) : [];
  const chart = data && buckets(data, hours);
  const failing = data ? data.bots.filter(bot => bot.status === 'error').length : 0;

  return <div className="page overview-page">
    <div className="page-head">
      <div>
        <h1>Umumiy ko‘rinish</h1>
        {data
          ? <p>{data.totals.bots} bot · {data.totals.running} tasi ishlayapti{failing ? ' · ' + failing + ' tasida xato' : ''}</p>
          : <p>Botlar holati yuklanmoqda…</p>}
      </div>
      <div className="head-actions">
        <button className="primary" onClick={addBot}><Plus size={16}/> Bot ulash</button>
      </div>
    </div>
    <div className="topbar">
      <label className="select-wrap"><span className="sr-only">Qaysi botlar</span>
        <select value={scope} onChange={e => setScope(e.target.value)}>
          <option value="">Barcha botlar</option>{bots.map(b => <option key={b.id} value={b.id}>{b.name}</option>)}</select></label>
      <form className="search grow-search" role="search" onSubmit={find}><Search size={15}/>
        <input aria-label="Foydalanuvchi qidirish" placeholder="Foydalanuvchi ismi, @username yoki ID…" value={query} onChange={e => setQuery(e.target.value)}/>
        <kbd>Enter</kbd></form>
      <div role="group" aria-label="Vaqt oralig‘i" className="segmented">
        {ranges.map(item => <button key={item.hours} aria-pressed={item.hours === hours} onClick={() => setHours(item.hours)}>{item.label}</button>)}
      </div>
    </div>
    {error && <p role="alert" className="error">{error}</p>}
    {!data ? <SkeletonTiles/> :
      <div className="tiles">
        <div className="tile"><span>Xabarlar, {range}</span><strong>{n(data.totals.messages)}</strong><small>{scope ? data.bots[0]?.name : 'barcha botlar bo‘yicha'}</small></div>
        <div className="tile" title="Davr ichida xabar yozgan har bir odam bir marta hisoblanadi"><span>Faol foydalanuvchilar</span><strong>{n(data.totals.active_users)}</strong><small>{n(data.totals.new_users)} tasi yangi</small></div>
        <button className={'tile' + (data.totals.unanswered ? ' warn' : '')} onClick={openInbox}>
          <span>Javobsiz suhbatlar</span><strong>{n(data.totals.unanswered)}</strong>
          <small>{data.totals.unanswered ? 'ochish uchun bosing' : 'hammasiga javob berilgan'}</small></button>
        <div className="tile"><span>Yig‘ish kechikishi, median</span><strong className="num">{seconds(data.totals.latency_median)}</strong>
          <small>{data.totals.latency_p95 != null ? 'p95 · ' + seconds(data.totals.latency_p95) : range + ' ichida yangi xabar yo‘q'}</small></div>
        <div className={'tile' + (data.totals.gaps ? ' bad' : '')}><span>Ma’lumot bo‘shliqlari</span><strong>{data.totals.gaps}</strong><small>{range} ichida</small></div>
      </div>}

    <div className="overview-columns">
      <div className="overview-primary">
        {!data ? <Loading/> : <section className="card">
          <div className="card-head"><h2>Botlar holati</h2></div>
          {data.bots.length ? <div className="scroll-x"><table className="grid-table">
            <thead><tr><th scope="col" style={{ width: '30%' }}>Bot</th><th scope="col">Holat</th><th scope="col">Oxirgi yig‘ish</th><th scope="col">Kechikish</th><th scope="col">Xabarlar</th><th scope="col">Foydal.</th><th scope="col">Bo‘shliq</th></tr></thead>
            <tbody>{data.bots.map(bot => <tr key={bot.id} className="clickable" onClick={() => openBot(bot.id)}>
              <th scope="row"><button className="link-cell" onClick={() => openBot(bot.id)}>{bot.name}</button></th>
              <td><StatusBadge status={bot.status}/></td>
              <td className={'num' + (bot.status === 'running' && staleMinutes(bot.cursor_updated_at) > 5 ? ' warn-text' : ' muted')}>{ago(bot.cursor_updated_at)}</td>
              <td className="num muted">{seconds(bot.latency_median)}</td>
              <td className="num">{n(bot.messages)}</td>
              <td className="num">{n(bot.users)}</td>
              <td className={'num' + (bot.gaps ? ' bad-text' : '')}>{bot.gaps}</td>
            </tr>)}</tbody>
          </table></div> : <p className="muted pad">Hali bot ulanmagan.</p>}
        </section>}

        {chart && <section className="card">
          <div className="card-head"><h2>Faollik</h2>
            <div className="legend"><span><i className="in"/>Kiruvchi</span><span><i className="out"/>Chiquvchi</span>
              {chart.slots.some(s => s.unknown) && <span><i className="unknown"/>Noma’lum</span>}</div></div>
          <div className="bars" role="img" aria-label={'Xabarlar soni, ' + range}>
            {chart.slots.map(slot => <div key={slot.start} title={chart.label(slot.start) + ' – ' + chart.label(slot.end) + ' · ' +
              slot.inn + ' kiruvchi, ' + slot.out + ' chiquvchi' + (slot.unknown ? ', ' + slot.unknown + ' noma’lum' : '')}>
              <i className="unknown" style={{ height: (slot.unknown / chart.max) * 100 + '%' }}/>
              <i className="out" style={{ height: (slot.out / chart.max) * 100 + '%' }}/>
              <i className="in" style={{ height: (slot.inn / chart.max) * 100 + '%' }}/>
            </div>)}
          </div>
          <div className="ticks num">{chart.ticks.map(slot => <span key={slot.start}>{chart.label(slot.start)}</span>)}</div>
        </section>}
      </div>
      <aside className="overview-secondary">
        {data && <section className="card">
          <div className="card-head"><h2>Ogohlantirishlar</h2></div>
          <div className="alerts">
            {alerts.length ? alerts.map((alert, i) => <button key={i} className={'alert ' + alert.tone} onClick={() => openBot(alert.bot.id)}>
              {alert.tone === 'danger' ? <AlertTriangle size={17}/> : <Clock size={17}/>}
              <span><strong>{alert.title}</strong><span>{alert.body}</span></span>
            </button>) : <p className="all-good"><CheckCircle2 size={17}/> Hammasi joyida</p>}
          </div>
        </section>}
        <ServerMonitor apiKey={apiKey}/>
      </aside>
    </div>
    <ArchiveStatistics apiKey={apiKey}/>
  </div>;
}
