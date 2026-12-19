import { useEffect, useState } from 'react';
import { AlertCircle, CheckCircle2, ChevronLeft, ChevronRight } from 'lucide-react';
import type { Status } from './api';

export const statusLabel: Record<Status, string> = {
  starting: 'Ulanmoqda', running: 'Ishlayapti', stopped: 'To‘xtatilgan', error: 'Xato',
};

export function dateOf(value: string) {
  if (value.includes('T')) return new Date(value);
  const iso = value.replace(' ', 'T');
  return new Date(/[+-]\d{2}:\d{2}$|Z$/.test(iso) ? iso : iso + 'Z');
}

export function timeOf(date: Date) {
  return date.toLocaleTimeString('uz-UZ', { hour: '2-digit', minute: '2-digit' });
}

// Browsers often lack Uzbek month names ("M05"), so they are spelled out here.
const months = ['yanvar', 'fevral', 'mart', 'aprel', 'may', 'iyun', 'iyul', 'avgust', 'sentabr', 'oktabr', 'noyabr', 'dekabr'];

export function fullDate(date: Date) {
  const year = date.getFullYear() === new Date().getFullYear() ? '' : ' ' + date.getFullYear();
  return date.getDate() + '-' + months[date.getMonth()] + year;
}

export function dayLabel(date: Date) {
  const today = new Date();
  if (date.toDateString() === today.toDateString()) return 'Bugun';
  const yesterday = new Date(today);
  yesterday.setDate(today.getDate() - 1);
  if (date.toDateString() === yesterday.toDateString()) return 'Kecha';
  return fullDate(date);
}

export function shortWhen(value: string | null) {
  if (!value) return '';
  const date = dateOf(value);
  const label = dayLabel(date);
  if (label === 'Bugun') return timeOf(date);
  if (label === 'Kecha') return 'Kecha';
  return String(date.getDate()).padStart(2, '0') + '.' + String(date.getMonth() + 1).padStart(2, '0') +
    (date.getFullYear() === new Date().getFullYear() ? '' : '.' + String(date.getFullYear()).slice(2));
}

export function ago(value: string | null) {
  if (!value) return '—';
  const seconds = Math.max(0, Math.round((Date.now() - dateOf(value).getTime()) / 1000));
  if (seconds < 60) return seconds + ' s oldin';
  if (seconds < 3600) return Math.round(seconds / 60) + ' daq oldin';
  if (seconds < 86400) return Math.round(seconds / 3600) + ' soat oldin';
  return Math.round(seconds / 86400) + ' kun oldin';
}

export function staleMinutes(value: string | null) {
  return value ? (Date.now() - dateOf(value).getTime()) / 60000 : Infinity;
}

export function personName(p: { first_name: string | null; last_name?: string | null; username: string | null; user_id: string }) {
  return [p.first_name, p.last_name].filter(Boolean).join(' ') || (p.username ? '@' + p.username : p.user_id);
}

export function Avatar({ id, name, size }: { id: string; name: string; size?: 'lg' }) {
  const letters = name.replace('@', '').split(/\s+/).filter(Boolean).slice(0, 2).map(part => part[0]).join('').toUpperCase();
  return <span aria-hidden="true" className={'avatar tint-' + (Number(id.slice(-1)) % 4) + (size ? ' ' + size : '')}>{letters || '?'}</span>;
}

export function StatusBadge({ status }: { status: Status }) {
  return <span className={'state ' + status}>{statusLabel[status]}</span>;
}

export const n = (value: number | null | undefined) => (value ?? 0).toLocaleString('uz-UZ').replace(/,/g, ' ');

export function Pager({ offset, size, total, onChange }: {
  offset: number; size: number; total: number; onChange(offset: number): void;
}) {
  if (!offset && total <= size) return null;
  return <nav className="pager" aria-label="Sahifalar">
    <button type="button" className="quiet small" aria-label="Oldingi sahifa" disabled={!offset}
      onClick={() => onChange(Math.max(0, offset - size))}><ChevronLeft size={16}/></button>
    <span className="num" aria-live="polite">{offset < total ? n(offset + 1) + '–' + n(Math.min(total, offset + size)) : '0'} / {n(total)}</span>
    <button type="button" className="quiet small" aria-label="Keyingi sahifa" disabled={offset + size >= total}
      onClick={() => onChange(offset + size)}><ChevronRight size={16}/></button>
  </nav>;
}

/* ── Yuklanish skeletlari ──────────────────────────────────────
   Matnli "Yuklanmoqda…" o'rniga kontent shaklidagi joy egallaydi,
   shunda har yangilanishda sahifa sakramaydi. */

export function SkeletonRows({ rows = 6, avatar = true }: { rows?: number; avatar?: boolean }) {
  return <div aria-hidden="true">
    {Array.from({ length: rows }, (_, i) => <div className="sk-row" key={i}>
      {avatar && <span className="sk sk-avatar"/>}
      <span className="sk-stack">
        <span className={'sk sk-line ' + (i % 3 === 0 ? 'w1' : 'w2')}/>
        <span className={'sk sk-line ' + (i % 2 ? 'w3' : 'w2')}/>
      </span>
    </div>)}
  </div>;
}

export function SkeletonTiles({ count = 5 }: { count?: number }) {
  return <div className="tiles" aria-hidden="true">
    {Array.from({ length: count }, (_, i) => <div className="sk sk-tile" key={i}/>)}
  </div>;
}

/** Ekran o'quvchilar uchun: yuklanayotgani eshitilsin. */
export function Loading({ label = 'Yuklanmoqda' }: { label?: string }) {
  return <span role="status" aria-live="polite" className="sr-only">{label}</span>;
}

/* ── Bildirishnomalar ──────────────────────────────────────────
   Harakat natijasi ko'rinib tursin: yuborildi, hal qilindi, nusxalandi. */

type Note = { id: number; text: string; tone: 'ok' | 'bad' };
let nextId = 1;
const listeners = new Set<(notes: Note[]) => void>();
let notes: Note[] = [];

function publish(next: Note[]) {
  notes = next;
  listeners.forEach(fn => fn(notes));
}

/** Pastda qisqa xabar ko'rsatadi. Xohlagan joydan chaqirish mumkin. */
export function toast(text: string, tone: 'ok' | 'bad' = 'ok') {
  const id = nextId++;
  publish([...notes, { id, text, tone }]);
  window.setTimeout(() => publish(notes.filter(note => note.id !== id)), tone === 'bad' ? 5000 : 3000);
}

export function Toasts() {
  const [list, setList] = useState<Note[]>(notes);
  useEffect(() => {
    listeners.add(setList);
    return () => { listeners.delete(setList); };
  }, []);
  if (!list.length) return null;
  return <div className="toasts" role="status" aria-live="polite">
    {list.map(note => <div key={note.id} className={'toast ' + note.tone}>
      {note.tone === 'bad' ? <AlertCircle size={16}/> : <CheckCircle2 size={16}/>}{note.text}
    </div>)}
  </div>;
}

/** Esc bosilganda chaqiruvchini yopadi (panel, oynacha). */
export function useEscape(active: boolean, close: () => void) {
  useEffect(() => {
    if (!active) return;
    function onKey(event: KeyboardEvent) {
      if (event.key !== 'Escape') return;
      if (event.target instanceof HTMLElement && event.target.closest('dialog')) return;
      close();
    }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });
}
