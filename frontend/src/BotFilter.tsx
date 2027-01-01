import { Layers } from 'lucide-react';
import type { BotRow } from './api';
import { statusLabel } from './ui';
import { Choice } from './Choice';

type Props = {
  bots: BotRow[]; value: string; onChange(id: string): void;
  label?: string; disabled?: boolean; counts?: Record<string, number>; sender?: boolean;
};

export function BotFilter({ bots, value, onChange, label = 'Bot', disabled, counts, sender }: Props) {
  const items = bots.map(bot => ({
    id: bot.id, name: bot.name, status: bot.status, alias: bot.telegram_id ?? undefined,
    detail: [statusLabel[bot.status], 'ID ' + (bot.telegram_id || bot.id),
      counts && (counts[bot.id] ?? 0) + ' navbatda'].filter(Boolean).join(' · '),
  }));
  const all = { id: '', name: 'Barcha botlar', detail: bots.length + ' ta bot' };
  return <Choice label={label} value={value} onChange={onChange} disabled={disabled}
    buttonId={sender ? 'send-bot' : undefined} icon={Layers} items={sender ? items : [all, ...items]}
    count={sender ? undefined : bots.length} reset={sender ? undefined : 'Barcha botlarga qaytish'}
    search={{ label: 'Botni qidirish', placeholder: 'Bot nomi yoki ID', empty: 'Bot topilmadi' }}/>;
}
