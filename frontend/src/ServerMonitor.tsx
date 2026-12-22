import { useEffect, useState, type CSSProperties } from 'react';
import { ArrowDownLeft, ArrowUpRight, Cpu, HardDrive, MemoryStick, Server } from 'lucide-react';
import { request, usePolling } from './api';

type Metrics = {
  host: { os: string; architecture: string; cpu_model: string; logical_cpus: number | null };
  measured_at: number; uptime_seconds: number; cpu_percent: number;
  cpu_history: { at: number; age: number; percent: number }[];
  memory: { used: number; total: number; available: number };
  disk: { used: number; available: number; reserved: number; total: number } | null;
  network: { rx_bytes_per_second: number | null; tx_bytes_per_second: number | null };
};

const number = new Intl.NumberFormat('uz-UZ', { maximumFractionDigits: 1 });
const clock = new Intl.DateTimeFormat('uz-UZ', { hour: '2-digit', minute: '2-digit', second: '2-digit' });

function size(bytes: number) {
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
  let unit = 0;
  while (bytes >= 1024 && unit < units.length - 1) { bytes /= 1024; unit++; }
  return number.format(bytes) + ' ' + units[unit];
}

function rate(bytes: number | null) { return bytes == null ? '—' : size(bytes) + '/s'; }
function percent(used: number, total: number) { return total > 0 ? 100 * used / total : 0; }
function uptime(seconds: number) {
  const hours = Math.floor(seconds / 3600);
  return hours >= 24 ? Math.floor(hours / 24) + ' kun ' + hours % 24 + ' soat'
    : hours ? hours + ' soat ' + Math.floor(seconds / 60) % 60 + ' daq' : Math.floor(seconds / 60) + ' daq';
}

function Storage({ disk }: { disk: Metrics['disk'] }) {
  if (!disk) return <p className="monitor-note">Arxiv diski haqida ma’lumot olinmadi.</p>;
  const used = percent(disk.used, disk.total);
  const reserved = percent(disk.reserved, disk.total);
  return <section className="monitor-storage">
    <div className="monitor-label"><HardDrive size={15}/><h3>Arxiv diski</h3>
      <span className="monitor-value">{size(disk.total)} jami</span></div>
    <div className="monitor-volume">
      <div className="monitor-ring" aria-hidden="true" style={{
        '--disk-used': used + '%', '--disk-occupied': (used + reserved) + '%',
      } as CSSProperties}><div><strong>{number.format(used)}<small>%</small></strong><span>band</span></div></div>
      <dl className="monitor-legend">
        <div><dt><i className="disk-used"/>Ishlatilgan</dt><dd>{size(disk.used)}</dd></div>
        <div><dt><i className="disk-free"/>Bo‘sh joy</dt><dd>{size(disk.available)}</dd></div>
        {disk.reserved > 0 && <div><dt><i className="disk-reserved"/>Tizim zaxirasi</dt><dd>{size(disk.reserved)}</dd></div>}
      </dl>
    </div>
  </section>;
}

export function ServerMonitor({ apiKey }: { apiKey: string }) {
  const [visible, setVisible] = useState(() => !document.hidden);
  useEffect(() => {
    const update = () => setVisible(!document.hidden);
    document.addEventListener('visibilitychange', update);
    return () => document.removeEventListener('visibilitychange', update);
  }, []);
  const { data, error } = usePolling(signal => request<Metrics>(apiKey, '/server/metrics', { signal, cache: 'no-store' }),
    [apiKey], visible ? 5000 : null);
  const live = Boolean(data && !error);
  return <section className="card server-monitor" aria-labelledby="monitor-title">
    <header className="monitor-head"><div className="monitor-icon"><Server size={18}/></div>
      <h2 id="monitor-title">Server holati</h2>
      <span className={'monitor-status' + (live ? ' is-live' : '')}>
        <i key={data?.measured_at} aria-hidden="true"/>{error ? 'Aloqa uzildi' : data ? 'Jonli' : 'Kutilmoqda'}
      </span>
    </header>
    {!data && !error && <p className="monitor-note" role="status">Server ko‘rsatkichlari olinmoqda…</p>}
    {error && <p className="error slim" role="status">{error}{data && ' · Oxirgi o‘lchov ko‘rsatilgan.'}</p>}
    {data && <>
      <div className="monitor-spec"><strong>{data.host.os}</strong> · {data.host.architecture}
        <span>{[data.host.cpu_model, data.host.logical_cpus && data.host.logical_cpus + ' mantiqiy yadro'].filter(Boolean).join(' · ')}</span></div>
      <Storage disk={data.disk}/>
      <div className="monitor-load">
        <div className="monitor-label"><Cpu size={15}/><h3>CPU yuklamasi</h3><strong className="monitor-value">{number.format(data.cpu_percent)}%</strong></div>
        <div className="monitor-history" role="img" aria-label={'Oxirgi 60 soniyadagi CPU yuklamasi, hozir ' + number.format(data.cpu_percent) + '%'}>
          {data.cpu_history.map(p => <i key={p.at} title={clock.format(p.at) + ' · ' + number.format(p.percent) + '%'}
            style={{ right: (p.age / 60 * 96) + '%', height: Math.max(2, p.percent) + '%' }}/>)}
        </div>
        <div className="monitor-axis"><span>−60 s</span><span>Hozir</span></div>
        <div className="monitor-label"><MemoryStick size={15}/><h3>Operativ xotira</h3>
          <strong className="monitor-value">{size(data.memory.used)} <small>/ {size(data.memory.total)}</small></strong></div>
        <div className="monitor-memory" aria-hidden="true"><i style={{ width: percent(data.memory.used, data.memory.total) + '%' }}/></div>
        <div className="monitor-traffic" aria-label="Server tarmog‘i">
          <span><ArrowDownLeft size={14}/>Kirim <b>{rate(data.network.rx_bytes_per_second)}</b></span>
          <span><ArrowUpRight size={14}/>Chiqim <b>{rate(data.network.tx_bytes_per_second)}</b></span>
        </div>
      </div>
      <footer className="monitor-foot"><span>Ish vaqti · {uptime(data.uptime_seconds)}</span>
        <time dateTime={new Date(data.measured_at).toISOString()} title="Oxirgi o‘lchov">{clock.format(data.measured_at)}</time></footer>
    </>}
  </section>;
}
