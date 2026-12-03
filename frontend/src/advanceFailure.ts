export type AdvanceFailure = {stage:string; code:string};

const stages: Record<string, string> = {
  long_term_narrative: 'План и события периода',
  long_term_extraction: 'Извлечение последствий',
  long_term_repair: 'Исправление последствий',
  long_term_arrival: 'Стартовая сцена',
  long_term_arrival_check: 'Проверка стартовой сцены',
};

const reasons: Record<string, string> = {
  output_limit: 'Исчерпан лимит выходных токенов ответа.',
  recovery_context_changed: 'Контекст сохранённого ответа изменился. Продолжите с подтверждённой игровой даты.',
  scene_contradiction: 'Сцена противоречит установленному канону.',
  network: 'Прервано сетевое соединение с моделью.',
  timeout: 'Превышено время ожидания ответа модели.',
  incomplete_response: 'Получен неполный ответ модели.',
  invalid_structure: 'Ответ модели не прошёл проверку структуры.',
  budget_preflight: 'В контексте модели недостаточно места для запроса и ответа.',
  call_budget: 'Исчерпан выделенный лимит обращений к модели.',
};

export function advanceFailure(failure: AdvanceFailure) {
  return (stages[failure.stage] || 'Обработка перехода') + '. ' +
    (reasons[failure.code] || 'Запрос к модели завершился ошибкой.');
}
