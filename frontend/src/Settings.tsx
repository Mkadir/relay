import { useEffect, useState, type FormEvent } from 'react';
import { ExternalLink, Eye, EyeOff, Save } from 'lucide-react';
import { request, usePolling, type Settings, type TelegramSettings } from './api';
import { toast } from './ui';

type Props = { apiKey: string; changed(): void };

const sourceLabel = (t: TelegramSettings) =>
  t.source === 'panel' ? 'Panel orqali saqlangan' : t.source === 'env' ? 'backend/.env faylidan olingan' : 'Kiritilmagan';

export function SettingsPage({ apiKey, changed }: Props) {
  const settings = usePolling(signal => request<Settings>(apiKey, '/settings', { signal }), [apiKey], 30000);
  const telegram = settings.data?.telegram;
  const [apiId, setApiId] = useState('');
  const [apiHash, setApiHash] = useState('');
  const [visible, setVisible] = useState(false);
  const [filled, setFilled] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  // Forma faqat birinchi yuklanishda to'ldiriladi — keyingi so'rovlar yozilayotgan qiymatni o'chirmasin.
  useEffect(() => {
    if (telegram && !filled) { setApiId(telegram.api_id ? String(telegram.api_id) : ''); setFilled(true); }
  }, [telegram, filled]);

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      const hash = apiHash.trim();
      const result = await request<Settings & { restarted: number }>(apiKey, '/settings/telegram', {
        method: 'POST', body: JSON.stringify({ api_id: Number(apiId.trim()), api_hash: hash || null }),
      });
      setApiHash('');
      setVisible(false);
      settings.reload();
      changed();
      toast('Saqlandi' + (result.restarted ? ' · ' + result.restarted + ' ta bot qayta ulanmoqda' : ''));
    } catch (cause) {
      setError((cause as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const hint = telegram?.api_hash_hint;
  return <div className="page settings">
    <div className="page-head"><div><h1>Sozlamalar</h1><p>Relay serverining umumiy sozlamalari.</p></div></div>

    <section className="card">
      <div className="card-head"><h2>Telegram API</h2>
        {telegram && <span className={'state ' + (telegram.source ? 'running' : 'error')}>{sourceLabel(telegram)}</span>}</div>
      <form className="settings-form" onSubmit={save}>
        <p className="muted">Relay botlarga MTProto orqali ulanadi, buning uchun Telegram ilova kalitlari kerak.
          Ularni <a href="https://my.telegram.org/apps" target="_blank" rel="noreferrer">my.telegram.org <ExternalLink size={12}/></a> → “API
          development tools” bo‘limidan oling.</p>

        <label htmlFor="api-id">API_ID</label>
        <input id="api-id" required inputMode="numeric" pattern="[1-9][0-9]{0,9}" title="Faqat raqamlar" autoComplete="off"
          placeholder="Masalan, 1234567" value={apiId} onChange={e => setApiId(e.target.value)} disabled={!telegram}/>

        <label htmlFor="api-hash">API_HASH</label>
        <div className="secret">
          <input id="api-hash" type={visible ? 'text' : 'password'} required={!hint} pattern="[0-9a-fA-F]{32}" title="32 belgili hex qator"
            autoComplete="off" spellCheck={false} disabled={!telegram} value={apiHash} onChange={e => setApiHash(e.target.value)}
            placeholder={hint ? 'Saqlangan: ••••' + hint + ' — almashtirish uchun yangisini kiriting' : '32 belgili qator'}/>
          <button type="button" className="icon" aria-label={visible ? 'Hashni yashirish' : 'Hashni ko‘rsatish'}
            onClick={() => setVisible(!visible)}>{visible ? <EyeOff/> : <Eye/>}</button>
        </div>
        <small className="muted">Hash shifrlangan holda saqlanadi va panelda to‘liq ko‘rsatilmaydi. Bo‘sh qoldirsangiz, saqlangani o‘zgarmaydi.
          {telegram?.source === 'env' && ' Panelda saqlangan qiymat backend/.env dagidan ustun turadi.'}</small>

        {(error || settings.error) && <p role="alert" className="error">{error || settings.error}</p>}
        <div className="settings-actions">
          <button className="primary" disabled={busy || !telegram}><Save size={15}/>{busy ? 'Saqlanmoqda…' : 'Saqlash'}</button>
          <small className="muted">Ishlab turgan botlarga tegilmaydi. Xato bilan to‘xtagan botlar yangi kalitlar bilan qayta ulanadi.</small>
        </div>
      </form>
    </section>
  </div>;
}
