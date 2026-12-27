import { expect, test } from 'vitest';
import { choiceText } from '../src/NarrativeChoice';

test('a complete action keeps its punctuation before editable speech', () => {
  const speech = 'Смотри.\nВот подпись.';
  for (const mark of ['.', '…', '!', '?', ':']) {
    const action = 'Придвинуть журнал' + mark;
    expect(choiceText({action: action + ' ', speech})).toBe(action + ' «' + speech + '»');
  }
  expect(choiceText({action: 'Позвать Миру', speech})).toBe('Позвать Миру: «' + speech + '»');
  expect(choiceText({action: '', speech})).toBe(speech);
});
