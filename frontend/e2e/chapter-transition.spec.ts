import {test, expect} from '@playwright/test';
import {gameAction} from './navigation';
import {chooseOption} from './choice-navigation';
import {defaults} from '../src/types';

test.afterEach(async ({request}) => { await request.post('/test/scene255-reset'); });

for (const period of ['month', '5 years', '20 years', '100 years'] as const) {
  test('LTA 04 · '+period, async ({page,request},info)=>{
    test.setTimeout(120000);
    const mobile=info.project.name==='mobile';
    const custom=period==='100 years';
    const full=period==='5 years';
    const selected=await (await request.post('/test/long-term-seed?sequential=true&custom='+custom)).json();
    const url='/api/saves/'+selected.save;
    const profile='chapter-'+selected.save;
    const skin=(full || custom) === mobile ? 'parchment' : 'graphite';
    const config={...defaults.game,model:period==='20 years'?'lta297-quiet':'lta297-test',context_length:65536};
    await request.put('/api/settings/'+profile,{data:{...defaults,game:config}});
    await request.put('/api/worlds/'+selected.world+'/presentation',{data:{theme_id:skin}});
    await page.addInitScript(({selected,profile})=>{
      localStorage.setItem('selection',JSON.stringify(selected));localStorage.setItem('profile',profile);
    },{selected,profile});
    const width=period==='month'?320:full?390:custom?430:360;
    if(mobile) await page.setViewportSize({width,height:780});
    const saved=async()=>(await request.get(url)).json();
    const initial=await saved();
    await page.goto('/');
    await gameAction(page,'Длительный переход');
    const dialog=page.getByRole('dialog',{name:'Длительный переход'});
    await chooseOption(dialog.getByLabel('Автономия героя'),'full');
    if(period==='month')await chooseOption(dialog.getByLabel('Единица перехода'),'months');
    else await dialog.getByLabel('Количество единиц перехода').fill(period.split(' ')[0]);
    await dialog.getByText('Подробности симуляции').click();
    await dialog.getByLabel('Лимит обращений к модели').fill(period==='month'?'0':'64');
    await dialog.getByRole('button',{name:'Подтвердить длительный переход'}).click();
    const book=page.getByRole('dialog',{name:'Что изменилось за это время'});
    const open=book.getByRole('button',{name:'Начать главу'});
    if(period==='month') {
      await page.getByRole('region',{name:'Незавершённый длительный переход'}).getByRole('button',{name:'Открыть хронику перехода'}).click();
      await book.getByRole('button',{name:'К результату перехода'}).click();
      await page.getByRole('region',{name:'Незавершённый длительный переход'}).getByRole('button',{name:'Завершить переход'}).click();
    }
    await expect(open).toBeVisible({timeout:45000});
    const completed=await saved();
    const turn=completed.turns.at(-1);
    expect(turn.user_text).toBe('');
    expect(turn.choices).toHaveLength(6);
    expect(turn.changes.chapter_number).toBe(2);
    expect(completed.turns).toHaveLength(initial.turns.length+1);
    if(period==='month') {
      expect(turn.variants).toHaveLength(2);
      expect(completed.state.last_long_term_advance.llm_calls).toBe(1);
    }
    if(full) {
      let release!: () => void;
      const paused = new Promise<void>(resolve => { release = resolve; });
      await page.route('**/chronicle/'+turn.active_variant_id, async route => {
        await paused;
        await route.continue();
      }, {times:1});
      await page.reload();
      try {
        await expect(open).toBeDisabled();
        await page.keyboard.press('Escape');
        await expect(book).toBeVisible();
      } finally { release(); }
      await expect(open).toBeEnabled();
      await book.screenshot({path:info.outputPath('chronicle.png')});
    }
    const film=page.locator('.chapter-screen');
    const skip=film.getByRole('button',{name:'Пропустить'});
    const video=!!process.env.LTA_RECORD && full && !mobile;
    if(video) await page.screencast.start({path:info.outputPath('chapter.webm'),size:{width:800,height:556}});
    if(full && mobile) {
      const session=await page.context().newCDPSession(page);
      await session.send('Emulation.setCPUThrottlingRate',{rate:4});
    }
    await open.click();
    await expect(film).toBeVisible();
    const centre=async()=>{
      const n=await film.locator('.chapter-needle').boundingBox();
      expect(Math.abs(n!.x-page.viewportSize()!.width/2)).toBeLessThan(2);
      const box=await skip.boundingBox();
      expect(box!.height).toBeGreaterThanOrEqual(44);
      expect(box!.width).toBeGreaterThanOrEqual(44);
    };
    await centre();
    if(full && mobile) {
      const timings=await page.evaluate(()=>new Promise<number[]>(resolve=>{
        const times:number[]=[];
        const frame=(now:number)=>{times.push(now);if(now-times[0]<2300)requestAnimationFrame(frame);else resolve(times);};
        requestAnimationFrame(frame);
      }));
      const intervals=timings.slice(1).map((t,i)=>t-timings[i]).sort((a,b)=>a-b);
      await info.attach('frame-times',{body:JSON.stringify({frames:timings.length,ms:timings.at(-1)!-timings[0],
        median:intervals[Math.floor(intervals.length*.5)],p95:intervals[Math.floor(intervals.length*.95)]}),contentType:'application/json'});
      expect(await film.locator('.chapter-dust i:visible').count()).toBeLessThanOrEqual(14);
    }
    if(full || period==='20 years') {
      await expect(film.locator('.chapter-elapsed')).toContainText('Прошло');
      await film.screenshot({path:info.outputPath('timeline-'+skin+'.png'),animations:'allow'});
    }
    if(period==='month') await skip.click();
    else if(period==='20 years') {
      if(mobile) {await page.setViewportSize({width:780,height:width});await centre();}
      await expect(film).toHaveAttribute('data-phase','hold');
      const end=await film.locator('.chapter-endpoint').boundingBox();
      const needle=await film.locator('.chapter-needle').boundingBox();
      expect(Math.abs(end!.x-needle!.x)).toBeLessThan(1.1);
      await page.keyboard.press('Escape');
    } else {
      await expect(film).toHaveAttribute('data-phase','title');
      const heading=film.getByRole('heading',{name:custom?/Письма, которые/: 'Свет в окнах мастерской'});
      await expect(heading).toHaveCSS('opacity','1');
      if(custom)await expect(film.locator('.chapter-sub')).toContainText('Инея 2126');
      await film.screenshot({path:info.outputPath('title-'+skin+'.png'),animations:'allow'});
      if(custom) {
        if(mobile){
          await page.setViewportSize({width:780,height:320});
          await centre();
          const titleBox=await heading.boundingBox(), subBox=await film.locator('.chapter-sub').boundingBox();
          expect(titleBox!.y).toBeGreaterThanOrEqual(0);
          expect(subBox!.y+subBox!.height).toBeLessThan((await skip.boundingBox())!.y);
        }
        await skip.click();
      }
    }
    await expect(film).toHaveCount(0);
    if(video) await page.screencast.stop();
    const cards=page.locator('.choices .narrative-choice-card');
    await expect(cards).toHaveCount(6);
    await expect(page.getByLabel('Своё действие или реплика')).toBeEnabled();
    await expect(page.locator('.turn').last()).toContainText('На его полях');
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    if(full) {
      await cards.nth(2).click();
      await expect(page.getByLabel('Своё действие или реплика')).toHaveValue(/Где ты его нашёл/);
      await page.getByRole('button',{name:'Отправить действие',exact:true}).click();
      await expect.poll(async()=>(await saved()).turns.length).toBe(completed.turns.length+1);
    }
    await page.reload();
    await expect(film).toHaveCount(0);
    await expect(book).toHaveCount(0);
    const final=await saved();
    expect(final.turns).toHaveLength(completed.turns.length+(full?1:0));
    if(full)expect(final.turns.at(-1).user_text).toContain('Где ты его нашёл');
    const history=page.locator('.turn').last();
    if(period==='month') {
      await history.getByRole('button',{name:'Предыдущий вариант'}).click();
      await expect(cards).toHaveCount(0);
      await history.getByRole('button',{name:'Следующий вариант'}).click();
      await expect(cards).toHaveCount(6);
      await page.getByText('Откат перехода',{exact:true}).click();
      await page.getByRole('button',{name:'Откатить весь переход'}).click();
      await page.getByRole('button',{name:'Подтвердить откат перехода'}).click();
      await expect.poll(async()=>(await saved()).turns.length).toBe(initial.turns.length);
      expect((await saved()).state.world_clock.minute).toBe(initial.state.world_clock.minute);
    }
    if(custom) {
      const replay=async()=>{
        await history.getByRole('button',{name:'Открыть хронику перехода'}).click();
        await book.getByRole('button',{name:'Повторить переход'}).click();
      };
      await replay();
      await expect(film).toHaveAttribute('data-phase','out');
      await page.keyboard.press('Escape');
      await expect(film).toHaveCount(0);
      await replay();
      await expect(film).toBeVisible();
      await page.reload();
      await expect(film).toHaveCount(0);
      await page.emulateMedia({reducedMotion:'reduce'});
      await replay();
      await expect(film).toHaveCount(0);
      await page.emulateMedia({reducedMotion:'no-preference'});
      await page.evaluate(()=>localStorage.setItem('presentation.animations','off'));
      await replay();
      await expect(film).toHaveCount(0);
      expect((await saved()).revision).toBe(completed.revision);
    }
  });
}
