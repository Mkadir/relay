export type Thread = { bot: string; user: string; message?: string };
export type Page =
  | { name: 'overview' | 'events' | 'users' | 'send' | 'settings' | 'media' | 'downloads' }
  | { name: 'inbox'; thread?: Thread | null }
  | { name: 'bot'; id: string };

export function pageHash(page: Page) {
  if (page.name === 'bot') return '#/bot/' + encodeURIComponent(page.id);
  if (page.name === 'inbox' && page.thread) {
    const { bot, user, message } = page.thread;
    return '#/inbox/' + [bot, user, ...(message ? [message] : [])].map(encodeURIComponent).join('/');
  }
  return '#/' + page.name;
}

export function pageFromHash(hash: string): Page {
  let parts: string[];
  try { parts = hash.replace(/^#\/?/, '').split('/').map(decodeURIComponent); }
  catch { return { name: 'overview' }; }
  const [name, bot, user, message] = parts;
  if (name === 'bot' && bot) return { name, id: bot };
  if (name === 'inbox') {
    if (bot && /^\d+$/.test(user ?? '') && (!message || /^[1-9]\d*$/.test(message))) {
      return { name, thread: { bot, user, message } };
    }
    return { name };
  }
  if (name === 'downloads' || name === 'media' || name === 'events' || name === 'users' || name === 'send' || name === 'settings') return { name };
  return { name: 'overview' };
}
