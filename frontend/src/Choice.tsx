import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react';
import { Check, ChevronDown, Search, Tag, X, type LucideIcon } from 'lucide-react';
import type { Status, TagCount } from './api';

type Item = { id: string; name: string; detail?: string; alias?: string; status?: Status; icon?: LucideIcon };
type Props = {
  items: Item[]; value: string; onChange(id: string): void;
  label: string; icon: LucideIcon; disabled?: boolean; buttonId?: string;
  search?: { label: string; placeholder: string; empty: string };
  reset?: string; count?: number;
};

export function Choice({ items, value, onChange, label, icon: Icon, disabled, buttonId, search, reset, count }: Props) {
  const popup = useRef<HTMLDialogElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const id = useId();
  const [query, setQuery] = useState('');
  const [active, setActive] = useState(0);
  const [open, setOpen] = useState(false);
  const selected = items.find(item => item.id === value);
  const SelectedIcon = selected?.icon ?? Icon;
  const term = query.trim().toLowerCase();
  const options = term ? items.filter(item => item.id &&
    [item.name, item.id, item.alias].some(s => s?.toLowerCase().includes(term))) : items;
  const current = Math.min(active, options.length - 1);
  const activeId = current < 0 ? undefined : id + '-' + current;
  const list = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const dialog = popup.current!;
    const viewport = window.visualViewport;
    function position() {
      // The on-screen keyboard can shrink only the visual viewport.
      const height = viewport?.height ?? window.innerHeight;
      dialog.style.setProperty('--visible-height', height + 'px');
      dialog.style.setProperty('--keyboard', Math.max(0, window.innerHeight - height - (viewport?.offsetTop ?? 0)) + 'px');
      const r = trigger.current!.getBoundingClientRect();
      const left = Math.max(12, Math.min(r.left, window.innerWidth - dialog.offsetWidth - 12));
      dialog.style.setProperty('--left', left + 'px');
      dialog.style.setProperty('--top', Math.max(12, Math.min(r.bottom + 6, window.innerHeight - dialog.offsetHeight - 12)) + 'px');
    }
    dialog.showModal();
    (input.current ?? list.current)?.focus();
    position();
    window.addEventListener('resize', position);
    viewport?.addEventListener('resize', position);
    viewport?.addEventListener('scroll', position);
    return () => {
      window.removeEventListener('resize', position);
      viewport?.removeEventListener('resize', position);
      viewport?.removeEventListener('scroll', position);
    };
  }, [open]);

  useEffect(() => {
    if (open) document.getElementById(id + '-' + current)?.scrollIntoView({block: 'nearest'});
  }, [open, current, query, id]);

  function choose(key: string) {
    popup.current?.close();
    onChange(key);
    trigger.current?.focus();
  }

  function navigate(e: KeyboardEvent) {
    if (e.nativeEvent.isComposing) return;
    if (e.key === 'Enter' || (!search && e.key === ' ')) {
      e.preventDefault();
      if (current >= 0) choose(options[current].id);
      return;
    }
    if (current < 0) return;
    if (e.key === 'ArrowDown') setActive((current + 1) % options.length);
    else if (e.key === 'ArrowUp') setActive((current + options.length - 1) % options.length);
    else if (!search && e.key === 'Home') setActive(0);
    else if (!search && e.key === 'End') setActive(options.length - 1);
    else return;
    e.preventDefault();
  }

  return <div className={'choice' + (value && reset ? ' chosen' : '')}>
    <button type="button" ref={trigger} id={buttonId} className="choice-trigger" disabled={disabled}
      aria-label={label + ': ' + (selected?.name ?? 'Tanlang')} title={selected?.name}
      aria-haspopup="dialog" aria-expanded={open} onClick={() => {
        setQuery(''); setActive(Math.max(0, items.findIndex(item => item.id === value))); setOpen(true);
      }}>
      {selected?.status ? <i className={'dot ' + selected.status}/> : <SelectedIcon size={15}/>}
      <span>{selected?.name ?? 'Tanlang'}</span>
      {!value && count != null && <small>{count}</small>}<ChevronDown size={14}/>
    </button>
    {value && reset && <button type="button" className="choice-reset" disabled={disabled}
      aria-label={reset} onClick={() => choose('')}><X size={15}/></button>}
    <dialog className={'choice-menu' + (search ? '' : ' compact')} ref={popup} aria-label={label} onClose={() => setOpen(false)}
      onClick={e => { if (e.target === popup.current) popup.current.close(); }}>
      <div className="choice-find">
        {search ? <><Search size={17}/>
          <input ref={input} role="combobox" aria-expanded={open} aria-controls={id} aria-autocomplete="list"
            aria-activedescendant={activeId} aria-label={search.label} placeholder={search.placeholder} value={query}
            onChange={e => { setQuery(e.target.value); setActive(0); }} onKeyDown={navigate}/>
        </> : <strong>{label}</strong>}
        <button type="button" className="icon" aria-label="Yopish" onClick={() => popup.current?.close()}><X size={16}/></button>
      </div>
      <div role="listbox" aria-label={label} id={id} className="choice-options" ref={list}
        tabIndex={search ? undefined : 0} aria-activedescendant={search ? undefined : activeId} onKeyDown={navigate}>
        {options.map((item, index) => {
          const ItemIcon = item.icon ?? Icon;
          return <div role="option" key={item.id} id={id + '-' + index} aria-selected={value === item.id}
            className={index === current ? 'highlight' : ''} onClick={() => choose(item.id)}>
            {item.status ? <i className={'dot ' + item.status}/> : <ItemIcon size={16}/>}
            <span>{item.name}{item.detail && <small>{item.detail}</small>}</span>
            {value === item.id && <Check size={17}/>}
          </div>;
        })}
        {!options.length && <div className="choice-empty" role="status">{search?.empty ?? 'Natija yo‘q'}</div>}
      </div>
    </dialog>
  </div>;
}

export function TagChoice({ tags, value, onChange, required = false }: {
  tags?: TagCount[]; value: string; onChange(id: string): void; required?: boolean;
}) {
  const items = (tags ?? []).map(t => ({ id: t.tag, name: t.tag, detail: t.users + ' ta foydalanuvchi' }));
  return <Choice label="Teg" value={value} onChange={onChange} icon={Tag}
    items={required ? items : [{ id: '', name: 'Barcha teglar' }, ...items]}
    reset={required ? undefined : 'Teg filtrini tozalash'}
    search={{label: 'Tegni qidirish', placeholder: 'Teg nomi', empty: 'Teg topilmadi'}}/>;
}
