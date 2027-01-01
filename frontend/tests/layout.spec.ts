import { test, expect } from '@playwright/test';

const views = {
  overview: '.board-item tbody tr', downloads: '.transfer-stats strong',
  users: '.users-table tbody tr', inbox: '.thread', 'inbox/demo00/9000000000': '.msg',
  media: '.library-item', 'bot/demo02': '.bot-head', send: '.composer',
  events: '.events-table tbody tr', settings: '.settings-form',
};

for (const [width, height] of [[320,568],[390,844],[412,915],[768,1024],[1366,768],[1920,1080],[2560,1440]]) {
  test(`panel ${width}`, async ({ page }) => {
    await page.setViewportSize({width, height});
    const errors: string[] = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('response', r => { if (r.status() >= 400) errors.push(r.status() + ' ' + r.url()); });
    async function inspect(name: string) {
      await page.evaluate(() => document.fonts.ready.then(() => true));
      const broken = await page.evaluate(() => {
        const failures = new Set<string>();
        for (const el of document.querySelectorAll<HTMLElement>(
          '.audience,.picker,.picker-list,.picked,.composer,.choice,.choice-menu,.choice-options,.tile,.page-head,.sidebar,.side-nav,.side-bots,.work,.threads-head,.chat-head,.msg,.media-card,.media-text,.drawer,dialog,.filters,.topbar,.dashboard,.board-content,.transfer-row,.bot-head,.alerts')) {
          if (el.clientWidth && el.scrollWidth > el.clientWidth + 2)
            failures.add(el.className + ' ' + el.scrollWidth + '/' + el.clientWidth);
        }
        for (const table of document.querySelectorAll<HTMLElement>('.users-table,.events-table,[data-card=bots] table')) {
          const host = table.parentElement!;
          if (host.clientWidth <= 660 && host.scrollWidth > host.clientWidth + 2)
            failures.add('table overflow: ' + table.className);
        }
        const admin = document.querySelector('.admin-block')!.getBoundingClientRect();
        const list = document.querySelector('.side-bots')!;
        if (list.clientHeight && list.scrollHeight > list.clientHeight && getComputedStyle(list).overflowY !== 'auto')
          failures.add('bot list not scrollable');
        for (const button of document.querySelectorAll('.sidebar button:not(.side-bots button)')) {
          const r = button.getBoundingClientRect();
          if (r.width && (r.left < 0 || r.right > innerWidth + 1 || r.bottom > innerHeight + 1 ||
             (admin.width && button.closest('nav') && r.right > admin.left + 1 && r.bottom > admin.top + 1)))
            failures.add('navigation ' + button.getAttribute('aria-label'));
        }
        return [...failures];
      });
      expect.soft(broken, name).toEqual([]);
      if (process.env.RELAY_SHOTS) await page.screenshot({
        path: process.env.RELAY_SHOTS + '/' + width + '-' + name + '.png', animations: 'disabled' });
    }
    for (const [route, selector] of Object.entries(views)) {
      await page.goto('/#/' + route);
      await page.locator(selector).first().waitFor();
      const name = route.replaceAll('/', '-');
      if (route === 'overview') {
        await expect(page.locator('.side-bots button')).toHaveCount(40);
        await page.locator('.monitor-spec').waitFor();
      }
      await inspect(name);
      if (route === 'overview') {
        if (process.env.RELAY_VISUAL) {
          await expect(page.locator('.sidebar')).toHaveScreenshot('sidebar-' + width + '.png');
          await expect(page.locator('.topbar')).toHaveScreenshot('filters-' + width + '.png');
        }
        if (width > 820) {
          const last = page.locator('.side-bots button').last();
          await last.scrollIntoViewIfNeeded();
          await expect(last).toBeInViewport({ratio: 0.95});
          await last.click({trial: true});
          await page.locator('.side-bots button').first().scrollIntoViewIfNeeded();
        }
      }
      if (route === 'overview' || route.startsWith('bot/')) {
        await page.locator('.head-actions button:not(.edit-board)').first().click();
        await page.locator('dialog[open]').waitFor();
        await inspect(name + '-dialog');
        await page.keyboard.press('Escape');
        await expect(page.locator('dialog[open]')).toHaveCount(0);
      }
      if (route === 'users' || route === 'events') {
        await page.locator(selector).first().click();
        await expect(page.locator('.drawer-head')).toBeInViewport();
        await inspect(name + '-drawer');
        await page.locator('.drawer-head button').click();
      }
      if (['overview','users','events','inbox','media','downloads'].includes(route)) {
        const trigger = page.locator('.choice-trigger').first();
        await trigger.click();
        const search = page.getByRole('combobox', {name: 'Botni qidirish'});
        await expect(search).toBeFocused();
        await expect(page.locator('.choice-menu[open]')).toBeInViewport({ratio: 0.99});
        await expect(page.getByRole('option').filter({hasText: 'Barcha botlar'})).toBeVisible();
        await inspect(name + '-picker');
        await search.press('ArrowDown');
        await expect(search).toHaveAttribute('aria-activedescendant', /-1$/);
        await search.press('ArrowUp');
        await expect(search).toHaveAttribute('aria-activedescendant', /-0$/);
        await search.fill('missing_bot');
        await expect(page.getByText('Bot topilmadi', {exact:true})).toBeVisible();
        await search.fill('7000000002');
        await expect(page.locator('dialog[open] [role=option]')).toHaveCount(1);
        await Promise.all([
          page.waitForResponse(r => r.url().includes('bot=demo02') && r.ok(), {timeout: 5000}),
          route === 'overview' ? search.press('Enter') : page.locator('dialog[open] [role=option]').click(),
        ]);
        await page.locator(selector).first().waitFor();
        await page.locator(".work").evaluate(el => el.scrollTop = 0);
        await expect(trigger).toContainText('Toshkent_Regional');
        await inspect(name + '-filter');
        await trigger.click();
        await search.fill('samarqand');
        await expect(page.locator('dialog[open] [role=option]')).toHaveCount(8);
        await search.press('Escape');
        await expect(trigger).toBeFocused();
        await page.locator('.choice-reset').click();
        await expect(trigger).toContainText('Barcha botlar');
      }
      const shortFilters = route === 'events' ? ['Tur', 'Yo‘nalish'] :
        route === 'media' ? ['Fayl turi'] : route === 'users' ? ['Holat'] : [];
      for (const [index, label] of shortFilters.entries()) {
        const button = page.getByRole('button', {name: new RegExp('^' + label + ':')});
        const original = await button.innerText();
        await button.click();
        const menu = page.locator('dialog[open] [role=listbox]');
        await expect(menu).toBeFocused();
        await inspect(name + '-options-' + index);
        await menu.press('ArrowDown');
        await menu.press('Enter');
        await expect(button).not.toHaveText(original);
        await page.locator('.choice-reset').click();
        await expect(button).toHaveText(original);
      }
      if (route === 'send') {
        const sender = page.locator('#send-bot');
        await sender.click();
        await expect(page.getByRole('option', {name: /Barcha botlar/})).toHaveCount(0);
        const search = page.getByRole('combobox', {name: 'Botni qidirish'});
        await search.fill('7000000002');
        await search.press('Enter');
        await expect(sender).toContainText('Toshkent_Regional');
        await page.getByRole('radio', {name: 'Teg bo‘yicha'}).check();
      }
      if (route === 'users' || route === 'send') {
        const tag = page.getByRole('button', {name: /^Teg:/});
        await tag.click();
        const search = page.getByRole('combobox', {name:'Tegni qidirish'});
        await search.fill('vip');
        await inspect(name + '-tags');
        await search.press('Enter');
        await expect(tag).toContainText('VIP');
        if (route === 'users') await page.locator('.choice-reset').click();
      }
      if (route === 'send') {
        await page.getByRole('radio', {name:/Tanlangan foydalanuvchilar/}).check();
        const row = page.locator('.picker-list [role=option]').first();
        await row.press('Space');
        await expect(row).toHaveAttribute('aria-selected', 'true');
        await inspect('send-recipients');
        await row.press('Enter');
        await expect(row).toHaveAttribute('aria-selected', 'false');
        await expect(page.getByRole('alertdialog')).toHaveCount(0);
      }
      if (route === 'downloads') {
        await page.getByRole('button', {name:'Sozlash', exact:true}).click();
        await page.locator('.transfers form').waitFor();
        await inspect('download-options');
      }
    }
    expect(errors).toEqual([]);
  });
}

for (const width of [320, 768, 1366]) {
  test('dashboard ' + width, async ({ page }) => {
    await page.setViewportSize({width, height: 850});
    await page.goto('/#/overview');
    const first = page.locator('[data-card=messages]');
    const second = page.locator('[data-card=users]');
    const edit = page.locator('.edit-board');
    const tools = page.locator('.board-tools');
    const save = tools.getByText('Saqlash');
    const reset = tools.getByTitle('Standart tartib');
    const x = async () => Math.round((await first.boundingBox())!.x);
    const height = async () => Math.round((await first.boundingBox())!.height);
    async function drag(selector: string, dx: number, dy: number) {
      const box = (await first.locator(selector).boundingBox())!;
      const a = box.x + box.width / 2, b = box.y + box.height / 2;
      await page.mouse.move(a,b);
      await page.mouse.down();
      await page.mouse.move(a+dx,b+dy,{steps:12});
      await page.mouse.up();
    }
    async function check() {
      await expect(page.locator('[data-card]')).toHaveCount(10);
      await expect.poll(() => page.locator('[data-card]').evaluateAll(items => {
        const boxes = items.map(item => item.getBoundingClientRect());
        return boxes.some((a,i) => a.left < 0 || a.right > innerWidth + 1 ||
          boxes.some((b,j) => i !== j && a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top));
      })).toBe(false);
    }
    await expect(first).toBeVisible();
    await page.locator('[data-card=bots] tbody tr').first().waitFor();
    const start = await x(), target = Math.round((await second.boundingBox())!.x);
    const initial = await height();
    await edit.click();
    await expect(tools).toBeVisible();
    if (process.env.RELAY_SHOTS) await page.screenshot({path: process.env.RELAY_SHOTS + '/' + width + '-editing.png'});
    await drag('.board-grip',target-start,0);
    await expect.poll(x).toBe(target);
    await expect.poll(async () => Math.round((await second.boundingBox())!.x)).toBe(start);
    await check();
    await drag('.react-resizable-handle-se',0,84);
    await expect.poll(height).toBe(initial+84);
    await check();
    await tools.getByTitle('Ortga qaytarish').click();
    await expect.poll(height).toBe(initial);
    await first.locator('.board-grip').press('Shift+ArrowDown');
    await save.click();
    await page.reload();
    await expect(first).toBeVisible();
    await expect.poll(x).toBe(target);
    await expect.poll(height).toBe(initial+42);
    await check();
    await edit.click();
    await reset.click();
    await expect.poll(x).toBe(start);
    await tools.getByText('Bekor qilish').click();
    await expect.poll(x).toBe(target);
    await edit.click();
    await reset.click();
    await save.click();
    await expect.poll(x).toBe(start);
    await check();
  });
}

for (const width of [390, 1366]) {
  test('workspace controls ' + width, async ({page}) => {
    await page.setViewportSize({width,height:860});
    await page.goto('/#/overview');
    await page.locator('.board-item tbody tr').first().waitFor();
    await expect(page.locator('html')).toHaveAttribute('data-palette','paper');
    await page.reload();
    await expect(page.locator('html')).toHaveAttribute('data-palette','paper');
    const saveView = async (name: string) => {
      if (process.env.RELAY_SHOTS) await page.screenshot({path: process.env.RELAY_SHOTS + '/' + width + '-' + name + '.png'});
    };
    const group = page.locator('.alert-group').first();
    await group.locator('summary').click();
    await expect(group.locator('button').first()).toBeVisible();
    await page.locator('.error-filter').click();
    await expect(page.locator('.alerts .warn')).toHaveCount(0);
    await page.locator('.error-filter').click();
    const sort = page.locator('.sort-bots').first();
    await sort.click();
    await expect(page.locator('th[aria-sort=descending]')).toHaveCount(1);
    await sort.click();
    await expect(page.locator('th[aria-sort=ascending]')).toHaveCount(1);
    const bars = page.locator('.bars');
    await bars.press('ArrowRight');
    await expect(bars.locator('.current')).toHaveCount(1);
    if (width < 821) {
      await page.locator('.mobile-more').click();
      await saveView('menu');
    }
    for (const [name, palette] of [['Grafit','graphite'],['Ko‘k','blue'],['Oltin','paper']]) {
      await page.getByRole('button',{name,exact:true}).click();
      await expect(page.locator('html')).toHaveAttribute('data-palette',palette);
      await page.locator('.work').evaluate(el => el.scrollTop = 0);
      await page.mouse.move(0,0);
      await saveView(palette);
      await expect(page.locator('html')).toHaveAttribute('data-theme','light');
      if (width < 821) await page.locator('.mobile-more').click();
    }
    await page.getByRole('button',{name:'Qorong‘i rejim'}).click();
    await page.reload();
    await expect(page.locator('html')).toHaveAttribute('data-palette','paper');
    await expect(page.locator('html')).toHaveAttribute('data-theme','dark');
    await page.locator('.board-item tbody tr').first().waitFor();
    await saveView('dark');
    if (width < 821) await page.locator('.mobile-more').click();
    await page.getByRole('button',{name:'Och rejim'}).click();
    await expect(page.locator('html')).toHaveAttribute('data-theme','light');
    await expect(page.locator('html')).toHaveAttribute('data-palette','paper');
    if (width < 821) {
      await page.locator('.mobile-more').click();
      await page.locator('#more-menu').getByText('Foydalanuvchilar').click();
      await expect(page.locator('.users-table')).toBeVisible();
    } else {
      await page.keyboard.press('Control+k');
      const input = page.getByRole('textbox',{name:'Botlar orasidan qidirish'});
      await expect(input).toBeFocused();
      await input.fill('7000000002');
      await expect(page.locator('.side-bots button')).toHaveCount(1);
      await input.press('Enter');
      await expect(page.locator('.bot-head h1')).toContainText('Toshkent_Regional');
    }
  });
}
