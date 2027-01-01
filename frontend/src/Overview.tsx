import { Dashboard } from './Dashboard';
import { BotFilter } from './BotFilter';
import { useState, type FormEvent } from 'react';
import { ChevronDown, ArrowDown, ArrowUp, ArrowUpDown, ArrowUpRight, AlertTriangle, CheckCircle2, Clock, Plus, Search, LayoutDashboard } from 'lucide-react';
import { request, usePolling, type BotRow, type Overview as Data, type OverviewBot } from './api';
import { ago, dateOf, fullDate, Loading, n, staleMinutes, StatusBadge, timeOf } from './ui';
import { activitySlots } from './pages';
import { ArchiveStatistics } from './ArchiveStatistics';
import { ServerMonitor } from './ServerMonitor';

const ranges = [{ hours: 1, label: '1 soat' }, { hours: 24, label: '24 soat' }, { hours: 168, label: '7 kun' }];

type Alert = { tone: 'danger' | 'warn'; bot: OverviewBot; title: string; body: string };

function alertsFor(bots: OverviewBot[]): Alert[] {
  const list: Alert[] = [];
  for (const bot of bots) {
    if (bot.status === 'error') {
      list.push({ tone: 'danger', bot, title: bot.name, body: bot.last_error || 'Telegram bilan aloqa yo‘q.' });
    } else if (bot.status === 'running' && staleMinutes(bot.cursor_updated_at) > 5) {
      list.push({ tone: 'warn', bot, title: bot.name,
        body: bot.cursor_updated_at ? 'Oxirgi yig‘ish ' + ago(bot.cursor_updated_at) : 'Birinchi yangilanish kutilmoqda.' });
    }
    if (bot.gaps > 0) {
      list.push({ tone: 'warn', bot, title: bot.name + ' — ' + bot.gaps + ' ta bo‘shliq',
        body: 'Telegram qaytarib bera olmagan oraliqlar bor.' });
    }
  }
  return list.sort((a,b) => Number(b.tone === 'danger') - Number(a.tone === 'danger'));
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
  const [sort, setSort] = useState<{ key: 'messages' | 'users' | 'gaps'; desc: boolean }>();
  const [errorsOnly, setErrorsOnly] = useState(false);
  const [editing, setEditing] = useState(false);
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

  const rows = sort ? data?.bots.slice().sort((a,b) => (a[sort.key] - b[sort.key]) * (sort.desc ? -1 : 1)) : data?.bots;
  function column(key: 'messages' | 'users' | 'gaps', label: string) {
    const active = sort?.key === key;
    const Icon = !active ? ArrowUpDown : sort.desc ? ArrowDown : ArrowUp;
    return <th scope="col" aria-sort={active ? sort.desc ? 'descending' : 'ascending' : 'none'}>
      <button className="sort-bots" onClick={() => setSort(!active ? {key,desc:true} : sort.desc ? {key,desc:false} : undefined)}>
        {label}<Icon size={12}/></button></th>;
  }
  const visibleAlerts = errorsOnly ? alerts.filter(a => a.tone === 'danger') : alerts;
  return <div className="page overview-page">
    <div className="page-head">
      <div>
        <h1>Umumiy ko‘rinish</h1>
        {data
          ? <p>{data.totals.bots} bot · {data.totals.running} tasi ishlayapti{failing ? ' · ' + failing + ' tasida xato' : ''}</p>
          : <p>Botlar holati yuklanmoqda…</p>}
      </div>
      <div className="head-actions">
        {!editing && <button className="quiet edit-board" onClick={() => setEditing(true)}><LayoutDashboard size={16}/>Moslash</button>}
        <button className="primary" onClick={addBot}><Plus size={16}/> Bot ulash</button>
      </div>
    </div>
    <div className="topbar">
      <BotFilter bots={bots} label="Qaysi botlar" value={scope} onChange={setScope}/>
      <form className="search grow-search" role="search" onSubmit={find}><Search size={15}/>
        <input aria-label="Foydalanuvchi qidirish" placeholder="Foydalanuvchi ismi, @username yoki ID…" value={query} onChange={e => setQuery(e.target.value)}/>
        <kbd>Enter</kbd></form>
      <div role="group" aria-label="Vaqt oralig‘i" className="segmented">
        {ranges.map(item => <button key={item.hours} aria-pressed={item.hours === hours} onClick={() => setHours(item.hours)}>{item.label}</button>)}
      </div>
    </div>
    {error && <p role="alert" className="error">{error}</p>}
    <Dashboard editing={editing} finish={() => setEditing(false)} cards={{
      messages: !data ? <Loading/> : <div className="tile"><span>Xabarlar, {range}</span><strong>{n(data.totals.messages)}</strong><small>{scope ? data.bots[0]?.name : 'barcha botlar bo‘yicha'}</small></div>,
      users: !data ? <Loading/> : <div className="tile" title="Davr ichida xabar yozgan har bir odam bir marta hisoblanadi"><span>Faol foydalanuvchilar</span><strong>{n(data.totals.active_users)}</strong><small>{n(data.totals.new_users)} tasi yangi</small></div>,
      unanswered: !data ? <Loading/> : <button className={'tile' + (data.totals.unanswered ? ' warn' : '')} onClick={openInbox}>
          <span>Javobsiz suhbatlar <ArrowUpRight size={13}/></span><strong>{n(data.totals.unanswered)}</strong>
          <small>{data.totals.unanswered ? 'Javob kutilmoqda' : 'hammasiga javob berilgan'}</small></button>,
      latency: !data ? <Loading/> : <div className="tile"><span>Kechikish · median</span><strong className="num">{seconds(data.totals.latency_median)}</strong>
          <small>{data.totals.latency_p95 != null ? 'p95 · ' + seconds(data.totals.latency_p95) : range + ' ichida yangi xabar yo‘q'}</small></div>,
      gaps: !data ? <Loading/> : <div className={'tile' + (data.totals.gaps ? ' bad' : '')}><span>Ma’lumot bo‘shliqlari</span><strong>{data.totals.gaps}</strong><small>{range} ichida</small></div>,
      bots: !data ? <Loading/> : <section className="card">
          <div className="card-head"><h2>Botlar holati</h2><span>{data.bots.length} ta bot</span></div>
          {data.bots.length ? <div className="scroll-x"><table className="grid-table">
            <thead><tr><th scope="col" style={{ width: '30%' }}>Bot</th><th scope="col">Holat</th><th scope="col">Oxirgi yig‘ish</th><th scope="col">Kechikish</th>{column('messages','Xabarlar')}{column('users','Odamlar')}{column('gaps','Bo‘shliq')}</tr></thead>
            <tbody>{rows?.map(bot => <tr key={bot.id} className="clickable" onClick={() => openBot(bot.id)}>
              <th scope="row"><button className="link-cell" title={bot.name} onClick={() => openBot(bot.id)}>{bot.name}</button></th>
              <td><StatusBadge status={bot.status}/></td>
              <td className={'num' + (bot.status === 'running' && staleMinutes(bot.cursor_updated_at) > 5 ? ' warn-text' : ' muted')}>{ago(bot.cursor_updated_at)}</td>
              <td className="num muted">{seconds(bot.latency_median)}</td>
              <td className="num">{n(bot.messages)}</td>
              <td className="num">{n(bot.users)}</td>
              <td className={'num' + (bot.gaps ? ' bad-text' : '')}>{bot.gaps}</td>
            </tr>)}</tbody>
          </table></div> : <p className="muted pad">Hali bot ulanmagan.</p>}
        </section>,
      activity: chart && <ActivityChart key={path} chart={chart} range={range}/>,
      alerts: data && <section className="card">
          <div className="card-head"><h2>Ogohlantirishlar <small>{alerts.length}</small></h2>
            <button className="error-filter" aria-pressed={errorsOnly} onClick={() => setErrorsOnly(!errorsOnly)}>
              {errorsOnly ? 'Hammasi' : 'Xatolar · ' + failing}</button></div>
          <div className="alerts">
            {visibleAlerts.length ? <AlertGroups alerts={visibleAlerts} openBot={openBot}/> :
              <p className="all-good"><CheckCircle2 size={17}/> {errorsOnly ? 'Xatolar yo‘q' : 'Hammasi joyida'}</p>}
          </div>
        </section>,
      server: <ServerMonitor apiKey={apiKey}/>,
      archive: <ArchiveStatistics apiKey={apiKey}/>,
    }}/>
  </div>;
}

function ActivityChart({ chart, range }: { chart: ReturnType<typeof buckets>; range: string }) {
  const [cursor, setCursor] = useState<number | null>(null);
  const { slots, max, label } = chart;
  const point = cursor == null ? undefined : slots[cursor];
  const total = (key: 'inn' | 'out' | 'unknown') => point ? point[key] : slots.reduce((sum, slot) => sum + slot[key], 0);
  return <section className="card activity-chart">
    <div className="card-head"><h2>Faollik</h2>
      <span className="num">{point ? label(point.start) + ' – ' + label(point.end) : range}</span>
    </div>
    <div className="legend">
      <span><i className="in"/>Kiruvchi <b>{n(total('inn'))}</b></span>
      <span><i className="out"/>Chiquvchi <b>{n(total('out'))}</b></span>
      {!!total('unknown') && <span><i className="unknown"/>Noma’lum <b>{n(total('unknown'))}</b></span>}
    </div>
    <div className="plot">
      <div className="scale"><span>{n(max)}</span><span>{n(Math.round(max/2))}</span><span>0</span></div>
      <div className="bars" role="slider" tabIndex={0} aria-label={'Xabarlar soni, ' + range}
        aria-valuemin={0} aria-valuemax={Math.max(0, slots.length - 1)} aria-valuenow={cursor ?? 0}
        aria-valuetext={(point ? label(point.start) : range) + ' · ' + n(total('inn')) + ' kiruvchi · ' + n(total('out')) + ' chiquvchi'}
        onPointerLeave={() => setCursor(null)} onBlur={() => setCursor(null)}
        onKeyDown={e => {
          if (e.key === 'Escape') setCursor(null);
          else if (slots.length && ['ArrowLeft','ArrowRight'].includes(e.key)) {
            e.preventDefault();
            const next = (cursor ?? (e.key === 'ArrowRight' ? -1 : slots.length)) + (e.key === 'ArrowRight' ? 1 : -1);
            setCursor(Math.max(0, Math.min(next, slots.length - 1)));
          }
        }}>
        {slots.map((slot, index) => <div key={slot.start} onPointerEnter={() => setCursor(index)} onClick={() => setCursor(index)}
          className={cursor === index ? 'current' : ''} title={label(slot.start) + ' – ' + label(slot.end) + ' · ' +
            slot.inn + ' kiruvchi, ' + slot.out + ' chiquvchi' + (slot.unknown ? ', ' + slot.unknown + ' noma’lum' : '')}>
          {(['unknown','out','inn'] as const).map(key => <i key={key} className={key} style={{height: slot[key]/max*100 + '%'}}/>)}
        </div>)}
      </div>
    </div>
    <div className="ticks num">{chart.ticks.map((tick,i) => <span key={i}>{label(tick.start)}</span>)}</div>
  </section>;
}

function AlertGroups({ alerts, openBot }: { alerts: Alert[]; openBot(id: string): void }) {
  const groups = new Map<string, Alert[]>();
  for (const alert of alerts) {
    const key = alert.tone + ':' + alert.body;
    const group = groups.get(key);
    if (group) group.push(alert);
    else groups.set(key, [alert]);
  }
  return Array.from(groups, ([key, group]) => {
    const first = group[0];
    const icon = first.tone === 'danger' ? <AlertTriangle size={16}/> : <Clock size={16}/>;
    if (group.length === 1) return <button key={key} className={'alert ' + first.tone} onClick={() => openBot(first.bot.id)}>
      {icon}<span><strong title={first.title}>{first.title}</strong><span>{first.body}</span></span>
    </button>;
    return <details key={key} className="alert-group">
      <summary className={'alert ' + first.tone}>{icon}
        <span><strong>{group.length} ta bot · {first.tone === 'danger' ? 'Xatolik' : 'Ogohlantirish'}</strong>
          <span>{first.body}</span></span><ChevronDown size={15}/></summary>
      {group.map(alert => <button key={alert.bot.id} onClick={() => openBot(alert.bot.id)}>
        <span>{alert.title}</span><ArrowUpRight size={14}/></button>)}
    </details>;
  });
}
