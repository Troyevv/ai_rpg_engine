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

export function advanceReview(reason?:string) {
  switch (reason) {
    case 'authored_stalled': return 'По одной из заданных линий два периода подряд не удалось подтвердить новые изменения.';
    case 'isolated_scene': return 'Модель описала отдельную сцену. Развитие за весь период пока не подтверждено.';
    case 'unconfirmed_episodes': return 'Ни один эпизод текущего периода не прошёл проверку. Игровая дата осталась на последней подтверждённой границе.';
    default: return 'Не удалось подтвердить развитие периода.';
  }
}
