import { useState, type ReactNode } from 'react';
import { Check, GripHorizontal, RotateCcw, Undo2, X } from 'lucide-react';
import GridLayout, { collides, noCompactor, useContainerWidth, type Layout, type LayoutItem } from 'react-grid-layout';
import 'react-grid-layout/css/styles.css';

const titles = {
  messages: 'Xabarlar', users: 'Faol foydalanuvchilar', unanswered: 'Javobsiz suhbatlar',
  latency: 'Yig‘ish kechikishi', gaps: 'Ma’lumot bo‘shliqlari', bots: 'Botlar holati',
  activity: 'Faollik', alerts: 'Ogohlantirishlar', server: 'Server holati', archive: 'Arxiv statistikasi',
};
type Card = keyof typeof titles;
type Cards = Record<Card, ReactNode>;
const ids = Object.keys(titles) as Card[];
const freeDrag = { ...noCompactor, allowOverlap: true };

function defaults(cols: number): Layout {
  const wide = cols === 20;
  const perRow = wide ? 5 : cols === 12 ? 3 : 2;
  const metrics = ids.slice(0, 5).map((i, index) => ({
    i, x: index % perRow * (cols / perRow), y: Math.floor(index / perRow) * 3,
    w: index === 4 && !wide ? cols - (index % perRow * (cols / perRow)) : cols / perRow,
    h: 3, minW: 3, minH: 3,
  }));
  const top = Math.ceil(5 / perRow) * 3;
  const left = wide ? 13 : cols;
  const panel = (i: Card, x: number, y: number, w: number, h: number) =>
    ({ i, x, y: y + top, w, h, minW: wide ? 6 : cols === 12 ? 5 : 4, minH: 5 });
  return [...metrics, panel('activity', 0, 0, left, 7), panel('bots', 0, 7, left, 12),
    panel('alerts', wide ? left : 0, wide ? 0 : 19, wide ? cols - left : cols, wide ? 7 : 8),
    panel('server', wide ? left : 0, wide ? 7 : 27, wide ? cols - left : cols, 17),
    panel('archive', 0, wide ? 19 : 44, left, wide ? 5 : 6)];
}

function load(key: string, cols: number): Layout {
  const base = defaults(cols);
  try {
    const data = JSON.parse(localStorage.getItem(key) ?? 'null');
    if (!Array.isArray(data)) return base;
    const layout = base.map(item => {
      const { x, y, w, h } = data.find(entry => entry.i === item.i);
      return { ...item, x, y, w, h };
    });
    for (const item of layout) {
      const { x, y, w, h } = item;
      if (![x,y,w,h].every(Number.isSafeInteger) || x < 0 || y < 0 || y > 10000 ||
          w < item.minW! || x + w > cols || h < item.minH! || h > 1000 ||
          layout.some(other => collides(item, other))) return base;
    }
    return layout;
  } catch { return base; }
}

// Keep intentional gaps. Swap matching cards, otherwise move only obstructed cards down.
function place(layout: Layout, next: LayoutItem): Layout {
  const old = layout.find(item => item.i === next.i)!;
  const placed = [next];
  const rest = layout.filter(item => item.i !== next.i).sort((a,b) => a.y - b.y || a.x - b.x);
  for (const item of rest) {
    const copy = { ...item };
    if (copy.x === next.x && copy.y === next.y && copy.w === old.w && copy.h === old.h &&
        old.w === next.w && old.h === next.h) {
      copy.x = old.x;
      copy.y = old.y;
    }
    let hit;
    while ((hit = placed.find(other => collides(copy, other)))) copy.y = hit.y + hit.h;
    placed.push(copy);
  }
  return layout.map(item => placed.find(p => p.i === item.i)!);
}

type Props = { cards: Cards; editing: boolean; finish(): void };

export function Dashboard(props: Props) {
  const { width, containerRef, mounted } = useContainerWidth();
  const cols = width >= 960 ? 20 : width >= 560 ? 12 : 6;
  return <div ref={containerRef} className="dashboard">
    {mounted && width > 0 && <Board key={cols} {...props} width={width} cols={cols}/>}
  </div>;
}

function Board({ cards, editing, finish, width, cols }: Props & { width: number; cols: number }) {
  const key = 'relay.dashboard.v1.' + cols;
  const [saved, setSaved] = useState(() => load(key, cols));
  const [history, setHistory] = useState<Layout[]>([]);
  const [error, setError] = useState(false);
  const layout = history[history.length - 1] ?? saved;
  function change(next: Layout) {
    setHistory(prev => [...prev.slice(-49), next]);
  }
  function update(item: LayoutItem | null) {
    if (!editing || !item) return;
    const old = layout.find(p => p.i === item.i)!;
    const w = Math.max(old.minW!, Math.min(cols, item.w));
    const h = Math.max(old.minH!, Math.min(1000, item.h));
    const x = Math.max(0, Math.min(cols - w, item.x));
    const y = Math.max(0, item.y);
    if (old.x !== x || old.y !== y || old.w !== w || old.h !== h)
      change(place(layout, { ...old, x, y, w, h }));
  }
  function close(save: boolean) {
    if (save) {
      try {
        localStorage.setItem(key, JSON.stringify(layout));
        setSaved(layout);
      } catch { setError(true); return; }
    }
    setError(false);
    setHistory([]);
    finish();
  }
  return <div className={editing ? 'board editing' : 'board'}>
    {editing && <div className="board-tools">
      <span>{cols === 20 ? 'Keng ekran' : cols === 12 ? 'O‘rta ekran' : 'Tor ekran'} · Kartani suring yoki burchagidan torting</span>
      <div>
        <button className="icon" aria-label="Ortga qaytarish" title="Ortga qaytarish" disabled={!history.length}
          onClick={() => setHistory(prev => prev.slice(0,-1))}><Undo2 size={16}/></button>
        <button className="icon" aria-label="Standart tartib" title="Standart tartib" onClick={() => change(defaults(cols))}><RotateCcw size={16}/></button>
        <button className="quiet" onClick={() => close(false)}><X size={14}/>Bekor qilish</button>
        <button className="primary" onClick={() => close(true)}><Check size={14}/>Saqlash</button>
      </div>
      {error && <p role="alert">Joylashuvni saqlab bo‘lmadi. Brauzer xotirasini tekshiring.</p>}
    </div>}
    <GridLayout width={width} layout={layout} compactor={freeDrag}
      gridConfig={{ cols, rowHeight: 30, margin: [12,12], containerPadding: [0,0] }}
      dragConfig={{ enabled: editing, handle: '.board-grip' }} resizeConfig={{ enabled: editing, handles: ['se','sw'] }}
      onDragStop={(_,__,item) => update(item)} onResizeStop={(_,__,item) => update(item)}>
      {ids.map(id => {
        const item = layout.find(p => p.i === id)!;
        return <div key={id} data-card={id} className="board-item">
          {editing && <button className="board-grip" aria-label={titles[id] + ' joylashuvi'}
            title="Yo‘nalish tugmalari bilan suring, Shift bilan o‘lchamni o‘zgartiring"
            onKeyDown={event => {
              const dx = Number(event.key === 'ArrowRight') - Number(event.key === 'ArrowLeft');
              const dy = Number(event.key === 'ArrowDown') - Number(event.key === 'ArrowUp');
              if (!dx && !dy) return;
              event.preventDefault();
              update(event.shiftKey ? { ...item, w: item.w + dx, h: item.h + dy } :
                { ...item, x: item.x + dx, y: item.y + dy });
            }}><GripHorizontal size={17}/><span>{item.w} × {item.h}</span></button>}
          <div inert={editing} className="board-content">{cards[id]}</div>
        </div>;
      })}
    </GridLayout>
  </div>;
}
