import {expect, type Page} from '@playwright/test';

export async function submitTurn(page: Page, savePath: string, expected: 'saved' | 'error') {
  const submitted = page.waitForResponse(response =>
    response.request().method() === 'POST' && new URL(response.url()).pathname === savePath + '/turns');
  await page.getByRole('button', {name: 'Отправить действие', exact: true}).click();
  const response = await submitted;
  expect(response.ok()).toBe(true);
  const {id} = await response.json();
  await expect.poll(async () => {
    const job = await page.request.get('/api/jobs/' + id);
    return (await job.json()).status;
  }).toBe(expected);
  return id;
}
