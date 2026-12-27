import {gameAction} from './navigation';
import {test,expect} from '@playwright/test';

test('a submitted skip cannot supply the next player action', async ({page,request})=>{
 const selected=await(await request.post('/test/seed')).json();
 await page.addInitScript(s=>localStorage.setItem('selection',JSON.stringify(s)),selected);
 await page.goto('/');
 await page.getByRole('button',{name:'Начать игру',exact:true}).click();
 await expect(page.locator('.choices button')).toHaveCount(6);
 await gameAction(page,'Пропустить время');
 await page.getByRole('button',{name:'+10 мин',exact:true}).click();
 const reason=page.getByLabel('Причина (необязательно)',{exact:true});
 await reason.fill('Иду на причал.');
 await page.getByRole('button',{name:'Пропустить 0 ч 10 мин',exact:true}).click();
 await expect(page.locator('.turn')).toHaveCount(2);
 await expect(page.locator('.choices button')).toHaveCount(6);
 await gameAction(page,'Пропустить время');
 await expect(reason).toHaveValue('');
 await expect(page.getByRole('button',{name:'Пропустить 1 ч 0 мин',exact:true})).toBeEnabled();
});

test('canonical date, observances and server time skip preview survive reload',async({page,request})=>{
 const errors:string[]=[];page.on('pageerror',e=>errors.push(e.message));
 const selected=await(await request.post('/test/calendar-seed')).json();
 await page.addInitScript(s=>localStorage.setItem('selection',JSON.stringify(s)),selected);
 await page.goto('/');
 await expect(page.getByRole('button',{name:'Открыть календарь',exact:true})).toContainText('8 октября 2026 года');
 await page.getByRole('button',{name:'Управление игрой',exact:true}).click();
 await page.getByRole('tab',{name:'Время',exact:true}).click();
 await page.getByText('Ближайшие даты',{exact:true}).click();
 await expect(page.getByText('9 октября 2026 года · День рождения: Вера Ларина')).toBeVisible();
 const before=await(await request.get(`/api/saves/${selected.save}`)).json();
 await gameAction(page,'Пропустить время');
 const dialog=page.getByRole('dialog').last();
 await dialog.getByRole('button',{name:'До полуночи',exact:true}).click();
 await expect(dialog).toContainText('9 октября 2026 года · Пт · 00:00');
 const unchanged=await(await request.get(`/api/saves/${selected.save}`)).json();
 expect(unchanged.revision).toBe(before.revision);
 expect(unchanged.state.world_clock.minute).toBe(before.state.world_clock.minute);
 await page.getByRole('dialog').last().getByRole('button',{name:'Закрыть',exact:true}).click();
 await page.reload();
 await expect(page.getByRole('button',{name:'Открыть календарь',exact:true})).toContainText('8 октября 2026 года');
 expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(page.viewportSize()!.width);
 expect(errors).toEqual([]);
});
