import {test,expect} from '@playwright/test';
import {diagnostics} from './navigation';
import {chooseOption} from './choice-navigation';
import {defaults} from '../src/types';

test.afterEach(async ({request}) => { await request.post('/test/scene255-reset'); });

for(const skin of ['graphite','parchment'])test('Восстановление трёхлетнего перехода · '+skin,async({page:initial,context,request},info)=>{
  let page=initial;
  test.setTimeout(120000);
  const mobile=info.project.name==='mobile';
  const size=mobile?{width:skin==='graphite'?320:390,height:800}:{width:1280,height:900};
  await page.setViewportSize(size);
  const selection=await (await request.post('/test/long-term-seed?sequential=true&wishes=true')).json();
  const url='/api/saves/'+selection.save;
  const saved=async()=>(await request.get(url)).json();
  const profile='recovery-'+selection.save;
  const config={...defaults.game,model:'wish-recovery-test',context_length:65536};
  await request.put('/api/settings/'+profile,{data:{...defaults,game:config}});
  await request.put('/api/worlds/'+selection.world+'/presentation',{data:{theme_id:skin}});
  await page.addInitScript(({selection,profile})=>{
    localStorage.setItem('selection',JSON.stringify(selection));localStorage.setItem('profile',profile);
    localStorage.setItem('presentation.animations','off');
  },{selection,profile});
  await request.post('/test/lta-provider-gate?release=false');
  try {
    const response=await request.post(url+'/long-term',{data:{request:{amount:3,unit:'years',autonomy:'full',wish_mode:'authored',max_llm_calls:2,
      wishes:'Илья с Соней начинают встречаться. Соня за это время переехала к Илье и живёт с ним и Мёрф.'},config,revision:(await saved()).revision}});
    expect(response.ok()).toBeTruthy();
    const {id}=await response.json();
    await page.goto('/');
    const screen=page.getByRole('region',{name:'Обработка длительного перехода'});
    await expect(screen).toContainText('Развитие заданных событий');
    if(!mobile&&skin==='graphite'){
      await context.setOffline(true);
      try {
        expect(await page.evaluate(async()=>{try{await fetch('/api/health',{cache:'no-store'});return false}catch{return true}})).toBe(true);
        const reopened=await context.newPage();
        await page.close();
        page=reopened;
      } finally { await context.setOffline(false); }
      await page.goto('/');
    } else await page.reload();
    const resumed=page.getByRole('region',{name:'Обработка длительного перехода'});
    await expect(resumed).toContainText('2026-07-10');
    expect((await saved()).job.id).toBe(id);
    await resumed.screenshot({scale:'css',path:info.outputPath('processing-'+skin+'.png')});
    if(mobile){
      for(const width of [320,360,390,430]) {
        await page.setViewportSize({width,height:800});
        expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
      }
      await page.setViewportSize({width:800,height:size.width});
      await expect(screen).toContainText('2029-07-10');
      expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
      await page.setViewportSize(size);
    }
  } finally { await request.post('/test/lta-provider-gate?release=true'); }
  const card=page.getByRole('region',{name:'Незавершённый длительный переход'});
  await expect(card).toBeVisible({timeout:30000});
  await page.reload();
  await expect(card).toContainText('2 / 2');
  await expect(page.getByLabel('Своё действие или реплика')).toBeDisabled();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  if(mobile){
    for(const width of [320,360,390,430,800]) {
      await page.setViewportSize({width,height:width===800?360:800});
      await expect(card.getByRole('button',{name:'Продолжить переход'})).toBeEnabled();
      expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    }
    await page.setViewportSize(size);
  }
  await card.screenshot({scale:'css',path:info.outputPath('recovery-'+skin+'.png')});
  await card.getByRole('button',{name:'Открыть хронику перехода'}).click();
  const book=page.getByRole('dialog',{name:'Что изменилось за это время'});
  await expect(book).toContainText('Ожидает продолжения');
  await book.getByRole('button',{name:'К результату перехода'}).click();
  const before=await saved();
  await expect(card.getByLabel('Дополнительный лимит')).toBeHidden();
  if(skin==='parchment'){
    await card.getByText('Настроить лимит вручную').click();
    await card.getByLabel('Дополнительный лимит').fill('48');
  }
  const launched=page.waitForRequest(req=>req.method()==='POST'&&new URL(req.url()).pathname===url+'/long-term');
  await card.getByRole('button',{name:'Продолжить переход'}).click();
  expect((await launched).postDataJSON().request.max_llm_calls).toBe(skin==='parchment'?48:null);
  await expect(book.getByRole('button',{name:'Начать главу'})).toBeVisible({timeout:45000});
  await expect(book.getByText('Реализовано полностью',{exact:true})).toHaveCount(2);
  await book.getByRole('button',{name:'Начать главу'}).click();
  await expect(page.locator('.choices .narrative-choice-card')).toHaveCount(6);
  await expect(page.getByLabel('Своё действие или реплика')).toBeEnabled();
  const after=await saved();
  expect(after.turns.length).toBe(before.turns.length+1);
  expect(after.state.world_clock.projection).toMatchObject({date:'2029-07-10',time:'21:06'});
  await page.getByLabel('Своё действие или реплика').fill('Я подхожу к столу.');
  await page.getByRole('button',{name:'Отправить действие',exact:true}).click();
  await expect.poll(async()=>(await saved()).turns.length).toBe(after.turns.length+1);
  await page.reload();
  await expect(page.locator('.turn').last()).toContainText('Соня ставит на стол третью чашку.');
});

test('Достигнут лимит ответа в первом периоде', async ({page,request})=>{
  const selection=await (await request.post('/test/long-term-seed?sequential=true')).json();
  const url='/api/saves/'+selection.save;
  const config={...defaults.game, model:'lta-length-test'};
  await page.addInitScript(value=>localStorage.setItem('selection',JSON.stringify(value)),selection);
  const revision=(await (await request.get(url)).json()).revision;
  const run=await request.post(url+'/long-term',{data:{request:{amount:3,unit:'years',max_llm_calls:2},config,revision}});
  expect(run.ok()).toBeTruthy();
  await page.goto('/');
  const card=page.getByRole('region',{name:'Незавершённый длительный переход'});
  await expect(card).toContainText('План и события периода. Исчерпан лимит выходных токенов ответа.');
  await page.reload();
  await expect(card.getByRole('button',{name:'Продолжить переход'})).toBeEnabled();
  await card.getByRole('button',{name:'Открыть хронику перехода'}).click();
  await expect(page.getByRole('dialog',{name:'Что изменилось за это время'})).toContainText('Исчерпан лимит выходных токенов ответа.');
});

test('Три обращения, точная причина остановки и выгрузка выбранного запроса', async ({page,request})=>{
  const selection=await (await request.post('/test/long-term-seed?sequential=true&wishes=true')).json();
  const url='/api/saves/'+selection.save;
  await page.addInitScript(value=>localStorage.setItem('selection',JSON.stringify(value)),selection);
  const config={...defaults.game,model:'lta-review-test'};
  const revision=(await (await request.get(url)).json()).revision;
  const result=await request.post(url+'/long-term',{data:{request:{amount:3,unit:'years',max_llm_calls:12,
    autonomy:'natural',wishes:'Развитие общего дела.'},config,revision}});
  expect(result.ok()).toBeTruthy();
  await page.goto('/');
  const card=page.getByRole('region',{name:'Незавершённый длительный переход'});
  await expect(card).toContainText('3 / 12');
  await expect(card).toContainText('Ни один эпизод текущего периода не прошёл проверку');
  await card.getByRole('button',{name:'Открыть хронику перехода'}).click();
  const book=page.getByRole('dialog',{name:'Что изменилось за это время'});
  await expect(book).toContainText('Ни один эпизод текущего периода не прошёл проверку');
  await book.getByRole('button',{name:'К результату перехода'}).click();
  const contextButton=page.getByRole('button',{name:'Контекст / usage',exact:true});
  if (await contextButton.isVisible()) await contextButton.click();
  else await diagnostics(page);
  const dialog=page.getByRole('dialog',{name:'Диагностика',exact:true});
  const turn=dialog.getByLabel('Ход диагностики'), req=dialog.getByLabel('Запрос диагностики');
  const accounting=await (await request.get(url+'/accounting')).json();
  const repair=accounting.requests.find((r:{stage:string})=>r.stage==='long_term_repair');
  const narrative=accounting.requests.find((r:{stage:string})=>r.stage==='long_term_narrative');
  for (const row of [repair,narrative]) {
    if (row===narrative) await chooseOption(turn,'all');
    await chooseOption(req,row.id);
    const getting=page.waitForEvent('download');
    await dialog.getByRole('button',{name:'Скачать диагностику'}).click();
    const file=await getting;
    const parts:Buffer[]=[];
    for await (const chunk of (await file.createReadStream())!) parts.push(Buffer.from(chunk));
    const data=JSON.parse(Buffer.concat(parts).toString('utf8'));
    expect(data.request).toMatchObject({id:row.id,job_id:row.job_id,stage:row.stage,response_text:row.response_text});
    expect(data.selection.turn).toBe((await turn.innerText()).trim());
    expect(data.selection.request).toBe((await req.innerText()).trim());
    expect(file.suggestedFilename()).toBe(('Ход '+data.selection.turn+' — Запрос '+data.selection.request+'.json').replaceAll(':','-'));
    expect(data.long_term_advance.report).toMatchObject({llm_calls:3,max_llm_calls:12,periods:[],review_reason:'unconfirmed_episodes'});
    expect(data.long_term_advance.report.diagnostics.some((d:{code:string})=>d.code==='lta_assessment_missing')).toBe(true);
    expect(data.attempts.map((r:{stage:string})=>r.stage)).toEqual(['long_term_narrative','long_term_extraction','long_term_repair']);
  }
  const getting=page.waitForEvent('download');
  await dialog.getByRole('button',{name:'Скачать всю попытку LTA'}).click();
  const file=await getting;
  const chunks:Buffer[]=[];
  for await (const chunk of (await file.createReadStream())!) chunks.push(Buffer.from(chunk));
  const bundle=JSON.parse(Buffer.concat(chunks).toString('utf8'));
  expect(file.suggestedFilename()).toContain(repair.job_id);
  expect(bundle.job_id).toBe(repair.job_id);
  expect(bundle.report.review_reason).toBe('unconfirmed_episodes');
  const expected=accounting.requests.filter((r:{job_id:string})=>r.job_id===repair.job_id).reverse();
  expect(bundle.requests.map((r:{id:string})=>r.id)).toEqual(expected.map((r:{id:string})=>r.id));
  for (let i=0;i<expected.length;i++) {
    expect(bundle.requests[i].messages).toEqual(expected[i].messages);
    expect(bundle.requests[i].response_text).toBe(expected[i].response_text);
  }
  const extraction=bundle.requests.find((r:{stage:string})=>r.stage==='long_term_extraction');
  const validations=Object.values(extraction.diagnostics.episode_validations);
  expect(validations).toContainEqual(expect.objectContaining({episode:1, diagnostics:expect.arrayContaining([
    expect.objectContaining({code:'lta_assessment_missing'})])}));
  expect(bundle.report.diagnostics.some((d:{code:string})=>d.code==='lta_assessment_missing')).toBe(true);
});
