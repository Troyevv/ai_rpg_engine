import {chooseOption} from './choice-navigation';
import {gameAction, nav, pickCharacter} from './navigation';
import {test,expect} from '@playwright/test';

test.afterEach(async ({request}) => {
  await request.post('/test/scene255-reset');
});

test('long-term advance preview, zero-budget commit, reload and responsive results',async({page,request})=>{
  const seed=await request.post('/test/long-term-seed');expect(seed.ok()).toBeTruthy();
  const selected=await seed.json();
  await page.addInitScript(s=>localStorage.setItem('selection',JSON.stringify(s)),selected);
  await page.goto('/');
  await gameAction(page,'Длительный переход');
  const dialog=page.getByRole('dialog').last();
  await dialog.getByLabel('Количество единиц перехода').fill('15');
  await dialog.getByText(/Подробности симуляции/).click();
  await dialog.getByLabel('Лимит обращений к модели').fill('0');
  const submit=dialog.getByRole('button',{name:'Подтвердить длительный переход'});
  await expect(submit).toBeEnabled();
  await submit.click();
  await expect(page.locator('.skip-diagnostics').filter({hasText:'Длительный переход'})).toBeVisible();
  await page.reload();
  await expect(page.locator('.skip-diagnostics').filter({hasText:'Длительный переход'})).toContainText('0 / 0');
  expect(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)).toBe(false);
  const saved=await(await request.get(`/api/saves/${selected.save}`)).json();
  expect(saved.state.last_long_term_advance.llm_calls).toBe(0);
});

test('209: father can play the delivery scene and advance again', async ({ page, request }) => {
  const seed = await request.post('/test/long-term-seed?pregnancy=true');
  expect(seed.ok()).toBeTruthy();
  const selected = await seed.json();
  await page.addInitScript(s => localStorage.setItem('selection', JSON.stringify(s)), selected);
  const saved = async () => (await request.get(`/api/saves/${selected.save}`)).json();
  await page.goto('/');
  async function advance(intermediate: boolean) {
    await gameAction(page, 'Длительный переход');
    const dialog = page.getByRole('dialog').last();
    await chooseOption(dialog.getByLabel('Единица перехода'), 'weeks');
    await dialog.getByLabel('Количество единиц перехода').fill('2');
    await dialog.getByText(/Подробности симуляции/).click();
    await dialog.getByLabel('Лимит обращений к модели').fill('0');
    const before = await saved();
    await dialog.getByRole('button', {name: 'Подтвердить длительный переход'}).click();
    await expect.poll(async () => (await saved()).turns.length).toBe(before.turns.length + 1);
    await page.getByRole('button',{name:intermediate?'К результату перехода':'Вернуться к игре',exact:true}).click();
    return (await saved()).state.last_long_term_advance;
  }
  const previewResponse = await request.post(`/api/saves/${selected.save}/long-term/preview`, {
    data: {amount: 2, unit: 'weeks', max_llm_calls: 0},
  });
  expect(previewResponse.ok()).toBeTruthy();
  const preview = await previewResponse.json();
  const stopped = await advance(true);
  expect(stopped.actual_target).toBe(1980);
  for (const report of [preview, stopped]) {
    expect(report.interruption).toEqual({kind: 'scene', minute: 1980});
    expect(JSON.stringify(report)).not.toContain('pregnancy_');
    const choice = report.decisions.find((row: {kind: string}) => row.kind === 'scene');
    expect(choice).toBeDefined();
    expect(choice).not.toHaveProperty('actor_ids');
  }
  await expect(page.locator('.advance-result')).toContainText('Можно остаться наблюдать');
  await page.reload();
  await page.getByLabel('Своё действие или реплика').fill('Я остаюсь рядом с Верой и держу её за руку.');
  await page.getByRole('button', {name: 'Отправить действие', exact: true}).click();
  await expect(page.locator('.turn').last()).toContainText('Вера родила.');
  await expect.poll(async () => (await saved()).job.status).toBe('saved');
  const resumed = await advance(false);
  expect(resumed.interruption).toBeNull();
  expect(resumed.actual_target).toBe(1981 + 14 * 1440);
});

test('#250 rejected LTA groups show incomplete coverage after reload', async ({page, request}) => {
  const {defaults} = await import('../src/types');
  const seed = await request.post('/test/long-term-seed');
  expect(seed.ok()).toBeTruthy();
  const selected = await seed.json();
  const profile = `lta250-${selected.save}`;
  await request.put(`/api/settings/${profile}`, {data: {...defaults, game: {
    ...defaults.game, model: 'lta250-test', context_length: 49152,
  }}});
  await page.addInitScript(({selected, profile}) => {
    localStorage.setItem('selection', JSON.stringify(selected));
    localStorage.setItem('profile', profile);
  }, {selected, profile});
  await page.goto('/');
  await gameAction(page, 'Длительный переход');
  const dialog = page.getByRole('dialog').last();
  await dialog.getByLabel('Количество единиц перехода').fill('15');
  await dialog.getByText(/Подробности симуляции/).click();
  await dialog.getByLabel('Лимит обращений к модели').fill('4');
  await dialog.getByRole('button', {name: 'Подтвердить длительный переход'}).click();
  const view = async () => (await request.get(`/api/saves/${selected.save}`)).json();
  await expect.poll(async () => (await view()).state.last_long_term_advance?.status).toBe('incomplete');
  const before = await view();
  expect(before.state.last_long_term_advance.rejected).toBe(true);
  expect(before.state.last_long_term_advance).not.toHaveProperty('coverage');
  expect(before.state.last_long_term_advance.llm_calls).toBeLessThanOrEqual(4);
  await page.reload();
  const result = page.locator('.advance-result');
  await expect(result).toContainText('Симуляция неполная');
  await expect(result).toContainText('отклонена при проверке');
  expect((await view()).state.last_long_term_advance).toEqual(before.state.last_long_term_advance);
  await expect(page.getByLabel('Своё действие или реплика')).toBeEnabled();
  expect(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)).toBe(false);
});

test('LTA 01 preserves the goal, event mode and portrait identity across reload', async ({page, request}, info) => {
  const seed = await request.post('/test/long-term-seed?sequential=true');
  expect(seed.ok()).toBe(true);
  const selected = await seed.json();
  const skin = info.project.name === 'mobile' ? 'parchment' : 'graphite';
  await request.put(`/api/worlds/${selected.world}/presentation`, {data: {theme_id:skin}});
  await page.addInitScript(s => localStorage.setItem('selection', JSON.stringify(s)), selected);
  const saved = async () => (await request.get(`/api/saves/${selected.save}`)).json();
  const art = async () => (await saved()).state.characters.find((c:{id:string}) => c.id==='qa_timur').procedural_portrait;
  async function portrait(label:string) {
    await nav(page, 'Мир');
    await nav(page, 'Персонажи');
    await pickCharacter(page, 'qa_timur');
    await page.locator('.character-profile .portrait-control .character-avatar').click();
    const img = page.locator('.portrait-original img');
    await expect(img).toBeVisible();
    await img.screenshot({path: info.outputPath(label+'.png')});
    await page.getByRole('button', {name:'Закрыть',exact:true}).click();
    await nav(page, 'Игра');
  }
  await page.goto('/');
  const before = await art();
  await portrait('before');
  await gameAction(page,'Длительный переход');
  const dialog = page.getByRole('dialog').last();
  await dialog.getByLabel('Количество единиц перехода').fill('8');
  await chooseOption(dialog.getByLabel('Характер развития событий'),'fateful');
  await dialog.getByText(/Подробности симуляции/).click();
  await dialog.getByLabel('Лимит обращений к модели').fill('1');
  const confirm = dialog.getByRole('button',{name:'Подтвердить длительный переход'});
  await confirm.click();
  await expect(page.getByRole('region',{name:'Незавершённый длительный переход'})).toContainText('Следующий период');
  const partial = (await saved()).state.last_long_term_advance;
  await page.reload();
  await gameAction(page,'Длительный переход');
  await chooseOption(dialog.getByLabel('Продолжение перехода'),'resume');
  await expect(dialog.getByLabel('Характер развития событий')).toContainText('Судьбоносный');
  await expect(dialog.getByLabel('Количество единиц перехода')).toHaveValue('8');
  await dialog.getByText(/Подробности симуляции/).click();
  await dialog.getByLabel('Лимит обращений к модели').fill('0');
  await confirm.click();
  await expect.poll(async () => (await saved()).state.last_long_term_advance.actual_target).toBe(partial.requested_target);
  expect(await art()).toEqual({...before,stage:'adult',visual_age:'young_adult'});
  await expect(page.getByRole('region',{name:'Незавершённый длительный переход'})).toBeVisible();
  await portrait('after');
  expect(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)).toBe(false);
});

test('LTA 02 stops for a choice and continues only the remainder on this branch', async ({page, request}, info) => {
  const {defaults} = await import('../src/types');
  const seed = await request.post('/test/long-term-seed?sequential=true');
  expect(seed.ok()).toBe(true);
  const selected = await seed.json();
  const profile = 'lta295-' + selected.save;
  const skin = info.project.name === 'mobile' ? 'parchment' : 'graphite';
  await request.put(`/api/worlds/${selected.world}/presentation`, {data: {theme_id:skin}});
  await request.put(`/api/settings/${profile}`, {data: {...defaults, game: {
    ...defaults.game, model:'lta295-test', context_length:65536,
  }}});
  await page.addInitScript(({selected, profile}) => {
    localStorage.setItem('selection', JSON.stringify(selected));
    localStorage.setItem('profile', profile);
  }, {selected, profile});
  const saved = async () => (await request.get(`/api/saves/${selected.save}`)).json();
  await page.goto('/');
  await gameAction(page, 'Длительный переход');
  const dialog = page.getByRole('dialog').last();
  await chooseOption(dialog.getByLabel('Автономия героя'), 'natural');
  await chooseOption(dialog.getByLabel('Характер развития событий'), 'fateful');
  await dialog.getByLabel('Пожелания на период').fill('Учиться в музее');
  await dialog.getByText('Ограничения героя', {exact:true}).click();
  await dialog.getByLabel('Переезд', {exact:true}).check();
  await dialog.getByLabel('Другие запреты').fill('Сохранить мастерскую');
  await expect(dialog.locator('.advance-confirmation')).toContainText('Естественное развитие · Судьбоносный');
  await expect(dialog.locator('.advance-confirmation')).toContainText('Сохранить мастерскую');
  expect(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
  const confirm = dialog.getByRole('button', {name:'Подтвердить длительный переход'});
  await confirm.click();
  const result = page.locator('.advance-result');
  await expect(result).toContainText('Поступить на обучение или отказаться');
  const decisionSave=await saved();
  const decisionTurn=decisionSave.turns.at(-1);
  const id=decisionTurn.variants.find((v:{id:string})=>v.id===decisionTurn.active_variant_id).job_id;
  const checkpoint=(await (await request.get('/api/jobs/'+id)).json()).advance_progress;
  expect(checkpoint).toMatchObject({stage:'decision',started:expect.any(Number),visible_changes:expect.any(Number)});
  expect(checkpoint).not.toHaveProperty('decisions');
  const stopped = decisionSave.state.last_long_term_advance;
  expect(stopped.actual_target).toBeLessThan(stopped.requested_target);
  expect(stopped.continuation).toBeUndefined();
  await page.reload();
  await result.getByRole('button', {name:'Принять решение'}).click();
  const input = page.getByLabel('Своё действие или реплика');
  await expect(input).toBeFocused();
  await input.fill('Отказываюсь от стажировки. Остаюсь в мастерской.');
  await page.getByRole('button', {name:'Отправить действие', exact:true}).click();
  await expect.poll(async () => (await saved()).state.last_long_term_advance?.continuation?.autonomy).toBe('natural');
  await page.reload();
  await result.getByRole('button', {name:'Продолжить оставшийся период'}).click();
  await expect(dialog.getByLabel('Автономия героя')).toBeDisabled();
  await expect(dialog.getByLabel('Пожелания на период')).toHaveValue('Учиться в музее');
  await expect(dialog.getByLabel('Характер развития событий')).toContainText('Судьбоносный');
  await dialog.getByText(/Ограничения героя/).click();
  await expect(dialog.getByLabel('Переезд', {exact:true})).toBeChecked();
  await dialog.getByText(/Подробности симуляции/).click();
  await dialog.getByLabel('Лимит обращений к модели').fill('0');
  await confirm.click();
  await expect.poll(async () => (await saved()).state.last_long_term_advance.actual_target).toBe(stopped.requested_target);
  expect((await saved()).state.last_long_term_advance.continuation).toBeUndefined();
  await expect(input).toBeDisabled();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('LTA 02 previews every pairing of autonomy and event direction', async ({page, request}) => {
  const seed = await request.post('/test/long-term-seed?sequential=true');
  const selected = await seed.json();
  await page.addInitScript(s => localStorage.setItem('selection', JSON.stringify(s)), selected);
  let preview: {autonomy: string; event_mode: string} | undefined;
  page.on('response', async response => {
    if (new URL(response.url()).pathname.endsWith('/long-term/preview') && response.ok()) {
      try { preview = await response.json(); } catch { /* Superseded preview. */ }
    }
  });
  await page.goto('/');
  await gameAction(page, 'Длительный переход');
  const dialog = page.getByRole('dialog').last();
  for (const autonomy of ['player_controlled', 'natural', 'full']) {
    await chooseOption(dialog.getByLabel('Автономия героя'), autonomy);
    for (const direction of ['predictable', 'balanced', 'unpredictable', 'fateful']) {
      await chooseOption(dialog.getByLabel('Характер развития событий'), direction);
      await expect.poll(() => [preview?.autonomy, preview?.event_mode]).toEqual([autonomy, direction]);
      await expect(dialog.getByRole('button', {name:'Подтвердить длительный переход'})).toBeEnabled();
    }
  }
});

test('LTA 03 compares historical portraits and reopens the selected chronicle from history', async ({page,request},info)=>{
  const {defaults}=await import('../src/types');
  const selected=await (await request.post('/test/long-term-seed?sequential=true')).json();
  const profile='lta296-'+selected.save;
  const url=`/api/saves/${selected.save}`;
  const config={...defaults.game,model:'lta295-test',context_length:65536};
  await request.put(`/api/settings/${profile}`,{data:{...defaults,game:config}});
  await request.put(`/api/worlds/${selected.world}/presentation`,{data:{theme_id:info.project.name==='desktop'?'graphite':'parchment'}});
  const saved=async()=>(await request.get(url)).json();
  const before=await saved();
  // An accepted, observed education phase precedes the calendar-only continuation.
  const start=await request.post(url+'/long-term',{data:{revision:before.revision,config,
    request:{amount:8,unit:'years',autonomy:'full',max_llm_calls:2}}});
  expect(start.ok()).toBe(true);
  await expect.poll(async()=>(await saved()).turns.length).toBe(before.turns.length+1);
  await page.addInitScript(({selected,profile})=>{
    localStorage.setItem('selection',JSON.stringify(selected));
    localStorage.setItem('profile',profile);
  },{selected,profile});
  await page.goto('/');
  await gameAction(page,'Длительный переход');
  const dialog=page.getByRole('dialog');
  await chooseOption(dialog.getByLabel('Продолжение перехода'),'resume');
  await dialog.getByText(/Подробности симуляции/).click();
  await dialog.getByLabel('Лимит обращений к модели').fill('0');
  await dialog.getByRole('button',{name:'Подтвердить длительный переход'}).click();
  const book=page.getByRole('dialog',{name:'Что изменилось за это время'});
  await page.getByRole('region',{name:'Незавершённый длительный переход'}).filter({hasText:'Периоды сохранены'})
    .getByRole('button',{name:'Открыть хронику перехода'}).click();
  await expect(book).toBeVisible();
  await chooseOption(book.getByLabel('Персонаж хроники'),'qa_timur');
  const pair=book.locator('.chronicle-portraits');
  await expect(pair).toContainText('12 лет');
  await expect(pair).toContainText('20 лет');
  const art=pair.locator('img');
  await expect(art).toHaveCount(2);
  await expect.poll(()=>art.evaluateAll(images=>images.every(img=>(img as HTMLImageElement).naturalWidth>0))).toBe(true);
  expect(await art.nth(0).getAttribute('src')).not.toEqual(await art.nth(1).getAttribute('src'));
  expect(await book.evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBe(true);
  await book.screenshot({path:info.outputPath('chronicle.png')});
  await book.getByRole('button',{name:'Хронология',exact:true}).click();
  await chooseOption(book.getByLabel('Категория хроники'),'Образование');
  await chooseOption(book.getByLabel('Персонаж хроники'),'qa_kirill');
  await expect(book.locator('.chronicle-timeline')).toContainText('Долгая стажировка');
  await expect(book.locator('.chronicle-timeline h3').first()).toContainText('День');
  await book.getByRole('button',{name:'К результату перехода'}).click();
  await page.reload();
  await page.getByRole('button',{name:'Управление игрой'}).click();
  await page.getByRole('tab',{name:'Хронология'}).click();
  await page.getByText('Хроники длительных переходов',{exact:true}).click();
  await page.route('**/chronicle/*', route=>route.fulfill({status:503, json:{detail:'Архив временно недоступен'}}),{times:1});
  // The earlier segment has its own report after the continuation.
  await page.getByRole('button',{name:/Хроника · ход/}).last().click();
  await expect(book.getByRole('alert')).toContainText('Архив временно недоступен');
  await book.getByRole('button',{name:'Повторить загрузку'}).click();
  await expect(book).toContainText('Оставшегося лимита недостаточно');
  await chooseOption(book.getByLabel('Категория хроники'),'Образование');
  await expect(book.locator('.chronicle-person')).toContainText('Долгая стажировка');
  await book.getByRole('button',{name:'Карточка',exact:true}).first().click();
  await expect(page.locator('.character-profile')).toBeVisible();
});
