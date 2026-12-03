import {test, expect} from '@playwright/test';
import {gameAction} from './navigation';
import {chooseOption} from './choice-navigation';
import {defaults} from '../src/types';

const story = 'Илья с Соней начинают встречаться. Соня за это время переехала к Илье и живёт с ним и Мёрф.';

test.afterEach(async ({request}) => { await request.post('/test/scene255-reset'); });

test('Пожелания периода: набор, подтверждённая связь, общий дом и перезагрузка', async ({page,request}) => {
  test.setTimeout(120000);
  const selection=await (await request.post('/test/long-term-seed?sequential=true&wishes=true')).json();
  const url='/api/saves/'+selection.save;
  const profile='wishes-'+selection.save;
  await request.put('/api/settings/'+profile,{data:{...defaults,game:{...defaults.game,model:'wish-test',context_length:65536}}});
  await page.addInitScript(({selection,profile})=>{
    localStorage.setItem('selection',JSON.stringify(selection));
    localStorage.setItem('profile',profile);
    localStorage.setItem('presentation.animations','off');
  },{selection,profile});
  await page.goto('/');
  await gameAction(page,'Длительный переход');
  const dialog=page.getByRole('dialog',{name:'Длительный переход'});
  const confirm=dialog.getByRole('button',{name:'Подтвердить длительный переход'});
  await chooseOption(dialog.getByLabel('Автономия героя'),'natural');
  await chooseOption(dialog.getByLabel('Режим пожеланий'),'desired');
  await expect(confirm).toBeEnabled();
  await dialog.getByLabel('Количество единиц перехода').fill('3');
  await expect(confirm).toBeEnabled();
  const wishes=dialog.getByLabel('Пожелания на период');
  const destination=dialog.locator('.advance-destination strong').last();
  const originalDate=await destination.innerText();
  const requests:string[]=[];
  let release!:()=>void;
  const pending=new Promise<void>(resolve=>{release=resolve;});
  let finishOld!:()=>void;
  const oldFinished=new Promise<void>(resolve=>{finishOld=resolve;});
  await page.route('**/long-term/preview?**',async route=>{
    const text=route.request().postDataJSON().wishes;
    requests.push(text);
    const response=await route.fetch();
    if(text==='.') {
      await pending;
      try { await route.fulfill({json:{...await response.json(),label:'Устаревший расчёт'}}); }
      catch { /* A superseded fetch may already be cancelled by Chromium. */ }
      finally { finishOld(); }
    } else await route.fulfill({response});
  });
  await wishes.fill('.');
  await expect.poll(()=>requests).toEqual(['.']);
  await wishes.focus();
  await wishes.press('Home');
  const position=async()=>wishes.evaluate(el=>{
    const panel=el.closest('[role=dialog]')!;
    const rect=panel.getBoundingClientRect();
    return [rect.x,rect.y,rect.width,rect.height,panel.scrollTop];
  });
  const initial=await position();
  try {
    for(const chunk of ['Илья с Соней ', 'начинают встречаться. ', 'Соня за это время переехала к Илье ', 'и живёт с ним и Мёрф']) {
      await wishes.pressSequentially(chunk,{delay:8});
      await expect(wishes).toBeFocused();
      expect(await position()).toEqual(initial);
      expect(await wishes.evaluate(el=>(el as HTMLTextAreaElement).selectionStart)).toBe((await wishes.inputValue()).length-1);
      await expect(destination).toHaveText(originalDate);
    }
    await expect(wishes).toHaveValue(story);
    await expect(confirm).toBeEnabled();
    expect(requests).toEqual(['.',story]);
  } finally { release(); }
  await oldFinished;
  await expect(destination).toHaveText(originalDate);
  expect(await position()).toEqual(initial);
  await confirm.click();
  const book=page.getByRole('dialog',{name:'Что изменилось за это время'});
  const results=book.getByRole('region',{name:'Пожелания на период'});
  await expect(results.getByText('Реализовано полностью',{exact:true})).toHaveCount(2,{timeout:40000});
  await book.getByRole('button',{name:'Начать главу'}).click();
  await expect(page.locator('.turn').last()).toContainText('Соня вешает рядом с ключами Ильи свой ключ');
  const saved=async()=>(await request.get(url)).json();
  const revision=(await saved()).revision;
  await page.reload();
  await expect(page.locator('.turn').last()).toContainText('Мёрф придерживает дверь кухни');
  const after=await saved();
  expect(after.revision).toBe(revision);
  expect(after.state.objective_relations).toContainEqual(expect.objectContaining({source_id:'ilya',target_id:'sonya',kind:'partner',status:'active'}));
  expect(after.state.residence_roles.residences).toContainEqual(expect.objectContaining({actor_id:'sonya',label:'Квартира Ильи и Мёрф',status:'active'}));
  await page.locator('.turn').last().getByRole('button',{name:'Открыть хронику перехода'}).click();
  await expect(results.getByText('Реализовано полностью',{exact:true})).toHaveCount(2);
});

test('Отдельный Thinking перехода при выключенном Thinking ведущего', async ({page,request}) => {
  const selection=await (await request.post('/test/long-term-seed?sequential=true')).json();
  const profile='lta-thinking-'+selection.save;
  const game={...defaults.game,provider:'deepseek',model:'deepseek-flash',thinking:'off'};
  await request.put('/api/settings/'+profile,{data:{...defaults,game}});
  await page.addInitScript(({selection,profile})=>{
    localStorage.setItem('selection',JSON.stringify(selection));
    localStorage.setItem('profile',profile);
  },{selection,profile});
  await page.goto('/');
  await gameAction(page,'Длительный переход');
  const dialog=page.getByRole('dialog',{name:'Длительный переход'});
  const field=dialog.getByLabel('Thinking длительного перехода',{exact:true});
  await chooseOption(field,'low');
  await chooseOption(field,'high');
  await dialog.getByText('Подробности симуляции',{exact:false}).click();
  await dialog.getByLabel('Лимит обращений к модели',{exact:true}).fill('0');
  const accepted=page.waitForResponse(r=>r.url().endsWith('/long-term') && r.request().method()==='POST');
  await dialog.getByRole('button',{name:'Подтвердить длительный переход'}).click();
  const response=await accepted;
  expect(response.ok(),await response.text()).toBeTruthy();
  expect(response.request().postDataJSON()).toMatchObject({request:{thinking:'high',max_llm_calls:0},config:{thinking:'off'}});
});
