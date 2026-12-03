import {expect, test} from '@playwright/test';
import {defaults} from '../src/types';
import type {RequestRecord} from '../src/Diagnostics';
import {chooseOption} from './choice-navigation';
import {diagnostics} from './navigation';
import {submitTurn} from './turn-job';

test.afterEach(async ({request}) => { await request.post('/test/scene255-reset'); });

test('Контекст / usage сохраняет игровой экран до и после открытия главы', async ({page, request}, info) => {
  test.setTimeout(90000);
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });

  const selection = await (await request.post('/test/long-term-seed?sequential=true')).json();
  const url = '/api/saves/' + selection.save;
  const profile = 'usage-' + selection.save;
  const config = {...defaults.game, model:'lta297-quiet', context_length:65536};
  await request.put('/api/settings/' + profile, {data:{...defaults, game:config}});
  if (info.project.name === 'mobile')
    await request.put('/api/worlds/' + selection.world + '/presentation', {data:{theme_id:'parchment'}});
  await page.addInitScript(({selection, profile}) => {
    localStorage.setItem('selection', JSON.stringify(selection));
    localStorage.setItem('profile', profile);
    localStorage.setItem('presentation.animations', 'off');
  }, {selection, profile});
  await page.goto('/');
  const input = page.getByLabel('Своё действие или реплика');
  const dialog = page.getByRole('dialog', {name:'Диагностика', exact:true});
  async function inspect(jobId: string, stage: 'narrative' | 'long_term_arrival_check') {
    await expect(input).toBeEnabled();
    const turn = page.locator('.turn[data-reading-id="' + jobId + '"]');
    await expect(turn).toBeVisible();
    const shortcut = turn.getByRole('button', {name:'Контекст / usage', exact:true});
    const [accounting] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname === url + '/accounting'),
      info.project.name === 'mobile' ? diagnostics(page) : shortcut.click(),
    ]);
    expect(accounting.status()).toBe(200);
    const records: RequestRecord[] = (await accounting.json()).requests;
    const row = records.find(r => r.job_id === jobId && r.stage === stage)!;
    expect(row).toBeDefined();
    const field = dialog.getByLabel('Запрос диагностики');
    if (stage === 'narrative') await chooseOption(field, row.id);
    await expect(field).toHaveJSProperty('value', row.id);
    const totals = dialog.locator('.usage-grid').first();
    for (const [label, value] of [['Input', '310'], ['Output', '80'], ['Cache', '16']]) {
      await expect(totals.locator('section').filter({has:page.getByText(label, {exact:true})}).locator('strong')).toHaveText(value);
    }
    await expect(dialog.getByText('Фактический ответ модели', {exact:true})).toBeVisible();
    if (stage === 'long_term_arrival_check') {
      expect(row.reasoning_tokens).toBe(32);
      await expect(dialog).toContainText('Из выходных токенов на размышления: 32');
      await expect(dialog.getByRole('region', {name:'Context Selection'})).toHaveCount(0);
    } else {
      expect(row.reasoning_tokens).toBeNull();
      await expect(dialog).not.toContainText('Из выходных токенов на размышления');
      await expect(dialog.getByRole('region', {name:'Context Selection'})).toBeVisible();
    }
    await page.keyboard.press('Escape');
    await expect(dialog).toBeHidden();
    await expect(input).toBeEnabled();
    expect(errors).toEqual([]);
  }
  async function normalTurn() {
    await input.fill('Я рассматриваю чертёж.');
    return submitTurn(page, url, 'saved');
  }
  await inspect(await normalTurn(), 'narrative');

  const revision = (await (await request.get(url)).json()).revision;
  const advance = await request.post(url + '/long-term', {data:{config, revision, request:{amount:1, unit:'months', autonomy:'full'}}});
  await expect(advance).toBeOK();
  const advanceId = (await advance.json()).id;
  await page.reload();
  await page.getByRole('button', {name:'Начать главу'}).click({timeout:45000});
  await expect(page.locator('.choices .narrative-choice-card')).toHaveCount(6);
  await inspect(advanceId, 'long_term_arrival_check');
  await page.reload();
  await inspect(advanceId, 'long_term_arrival_check');
  await inspect(await normalTurn(), 'narrative');
});
