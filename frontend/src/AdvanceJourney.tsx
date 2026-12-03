import {useEffect, useState} from 'react';
import {BookOpen, Pause, Milestone, RotateCcw} from 'lucide-react';
import {Button} from './components/ui/button';
import {advanceFailure, advanceReview} from './advanceFailure';
import type {Job, Save} from './types';
import './styles/advance-journey.css';

const stages: Record<string,string> = {
  prepare:'Подготовка длительного перехода', threads:'Подготовка сюжетных линий', plan:'Планирование следующего периода',
  simulate:'Симуляция жизни персонажей', authored:'Развитие заданных событий', extract:'Извлечение последствий',
  validate:'Проверка последствий', repair:'Исправление отклонённых последствий', commit:'Фиксация изменений игрового мира',
  saved_period:'Сохранение результатов периода', chronicle:'Подготовка хроники', chapter:'Подготовка новой главы',
  verify:'Проверка места, времени и участников сцены', scene:'Генерация стартовой сцены', social:'Жизнь города и сообщения', decision:'Ожидание решения игрока',
  budget:'Лимита недостаточно для следующего этапа', restore:'Восстановление перехода',
  scene_error:'Ошибка генерации сцены', error:'Ошибка обработки', stopped:'Переход остановлен', complete:'Переход завершён',
};

function Metric({label,value}:{label:string;value:string|number}) {
  return <div><dt>{label}</dt><dd>{value}</dd></div>;
}

export function AdvanceJourney({job,reconnecting,stop,retry,discard,busy}:{job:Job;reconnecting:boolean;
  stop:()=>void;retry:()=>void;discard:()=>void;busy:boolean}) {
  const p=job.advance_progress;
  const stopped=['stopped','error'].includes(job.status);
  const [clock,setClock]=useState(Date.now);
  useEffect(()=>{
    if(stopped)return;
    const id=setInterval(()=>setClock(Date.now()),1000);
    return ()=>clearInterval(id);
  },[stopped]);
  const seconds=p?Math.max(0,Math.floor(clock/1000-p.started)):0;
  const elapsed=Math.max(0,(p?.minute??0)-(p?.start??0));
  const span=(p?.target??0)-(p?.start??0);
  const stage=stopped?job.status:p?.stage??'prepare';
  return <section className="advance-journey" aria-label="Обработка длительного перехода">
    <header><Milestone aria-hidden/><span>Длительный переход</span><time>{Math.floor(seconds/60)}:{String(seconds%60).padStart(2,'0')}</time></header>
    <h2 role="status">{stages[stage]??stages.prepare}</h2>
    <div className="journey-current"><small>Подтверждённая дата</small><strong>{p?.current_label??'Уточняется'}</strong></div>
    <progress aria-label="Прогресс игрового календаря" value={elapsed} max={Math.max(1,span)}/>
    <dl className="journey-dates"><Metric label="Начало" value={p?.start_label??'—'}/><Metric label="Цель" value={p?.target_label??'—'}/></dl>
    <dl className="journey-metrics">
      <Metric label="Игровое время" value={Math.floor(elapsed/1440)+' д. '+Math.floor(elapsed%1440/60)+' ч. '+elapsed%60+' мин.'}/>
      {!!p?.previous_calls&&<Metric label="За весь переход" value={p.previous_calls+p.calls}/>}
      <Metric label="Период" value={p?.period||'—'}/>
      <Metric label="Обращения" value={(p?.calls??0)+' / '+(p?.limit??'—')}/>
      <Metric label="Пожелания" value={(p?.confirmed??0)+' / '+(p?.wishes??'—')}/>
      <Metric label="Доступных изменений" value={p?.visible_changes??0}/>
    </dl>
    <footer><p>{reconnecting?'Восстанавливается соединение.':stopped?'Продолжение использует сохранённые периоды. Отмена отбросит эту попытку и сохранит ранее опубликованную историю.':'При остановке подтверждённые периоды останутся в этой попытке для продолжения.'}</p>
      {stopped?<><Button disabled={busy} onClick={retry}>Продолжить переход</Button><Button variant="ghost" disabled={busy} onClick={discard}>Отменить попытку</Button></>:
        <Button variant="outline" disabled={busy} onClick={stop}><Pause size={16}/>Остановить</Button>}</footer>
  </section>;
}

type Report=NonNullable<Save['state']['last_long_term_advance']>;
export function AdvanceRecovery({report,busy,resume,chronicle,rollback}:{report:Report;busy:boolean;
  resume:(limit:number|null)=>void;chronicle:()=>void;rollback:()=>void}) {
  const final=report.actual_target>=report.requested_target;
  const sceneError=report.stop_reason==='arrival_error';
  const [limit,setLimit]=useState('');
  const single=final&&(!report.continuation||sceneError);
  const minimum=final||report.interval_prepared?1:2;
  const valid=limit==='' || (Number.isInteger(Number(limit)) && Number(limit)>=minimum && Number(limit)<=64);
  return <section className="advance-journey recovery" aria-label="Незавершённый длительный переход">
    <header><BookOpen aria-hidden/><span>Промежуточный результат</span></header>
    <h2>{final?'Периоды сохранены':'Симуляция приостановлена'}</h2>
    <div className="journey-current"><small>Достигнутая дата</small><strong>{report.current_label}</strong></div>
    <p>{report.failure?advanceFailure(report.failure):sceneError?'Не удалось сформировать стартовую сцену.':report.stop_reason==='story_review'?advanceReview(report.review_reason):
      report.stop_reason==='provider_error'?'Запрос к модели завершился ошибкой.':report.max_llm_calls===0?'Выбран переход без обращений к модели.':'Оставшегося лимита недостаточно для следующего этапа.'}</p>
    <dl className="journey-dates">{report.target_label&&<Metric label="Цель" value={report.target_label}/>}<Metric label="Следующий этап" value={final?(report.next_stage==='social_activity'?'Сообщения и новая глава':'Стартовая сцена'):'Следующий период'}/>
      {report.total_calls!==undefined&&report.total_calls>report.llm_calls&&<Metric label="За весь переход" value={report.total_calls}/>}
      <Metric label="Обращения за попытку" value={report.llm_calls+' / '+report.max_llm_calls}/></dl>
    {!single&&<details className="advance-details"><summary>Настроить лимит вручную</summary>
      <label>Дополнительный лимит <input aria-label="Дополнительный лимит" type="number" min={minimum} max={64}
        placeholder="Автоматически" value={limit} onChange={e=>setLimit(e.target.value)}/></label></details>}
    {!single && limit==='' && report.automatic_limit!==undefined && <p>Продолжение использует сохранённые периоды. До {report.automatic_limit} обращений за запуск.</p>}
    <footer>
      <Button disabled={busy||!valid} onClick={()=>resume(single ? report.scene_calls??1 : limit==='' ? null : Number(limit))}>{sceneError?'Повторить генерацию сцены':final?'Завершить переход':'Продолжить переход'}</Button>
      <Button variant="outline" onClick={chronicle}>Открыть хронику перехода</Button>
      <Button variant="ghost" disabled={busy} onClick={rollback}><RotateCcw size={15}/>Откатить переход</Button></footer>
  </section>;
}
