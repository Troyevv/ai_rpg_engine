import {useEffect, useRef, useState} from 'react';
import {ArrowRight, ArrowUpRight, BookOpen, CalendarDays, ListTree, UsersRound} from 'lucide-react';
import {advanceFailure, advanceReview, type AdvanceFailure} from './advanceFailure';
import {api} from './api';
import {Button} from './components/ui/button';
import {Choice} from './components/ui/choice';
import {Dialog, DialogContent, DialogDescription, DialogTitle} from './components/ui/dialog';
import {profileDate} from './gameDate';
import {ViewablePortrait, type PortraitSubject} from './Portrait';
import type {Save, Turn} from './types';
import {ChapterTransition, type Chapter} from './ChapterTransition';
import './styles/advance-chronicle.css';

type Side = Omit<PortraitSubject,'id'> & {age:number|string|null};
type Change = {category:string;label:string;before:string|number|null;after:string|number|null};
type Person = {id:string;name:string;hero:boolean;before:Side|null;after:Side;changes:Change[]};
type Entry = Change & {minute:number|null;date:string|null;actors:string[];basis?:string};
type Report = {
  chapter?:Chapter;
  failure?:AdvanceFailure;
  review_reason?:string;
  wish_mode?:'authored'|'desired';
  wishes?:{text:string; status:'fulfilled'|'partial'|'unfulfilled'|'unconfirmed'|'pending'; reason:string}[];
  calendar?:{system?:string;month_names?:string[]};unknown?:boolean;start:string;end:string;target:string;stop:'decision'|'budget'|'arrival_error'|'call'|'protagonist'|'boundary'|'provider_error'|'story_review'|null;
  calendar_only:boolean;intermediate:boolean;incomplete:boolean;rejected:boolean;unattempted:boolean;people:Person[];timeline:Entry[];
};

function ageLabel(n:number) {
  const form = new Intl.PluralRules('ru').select(n);
  return n+' '+(form==='one'?'год':form==='few'?'года':'лет');
}

function Comparison({row}:{row:Change}) {
  return <div className="chronicle-values">
    <span aria-label="До перехода">{row.before ?? '—'}</span>
    <ArrowRight aria-hidden size={14}/>
    <strong aria-label="После перехода">{row.after ?? '—'}</strong>
  </div>;
}

function PortraitPair({person,saveId,path}:{person:Person;saveId:number;path:string}) {
  return <div className="chronicle-portraits">{(['before','after'] as const).map(side=>{
    const value=person[side];
    const asset=value?.portrait?.asset_id;
    return <figure key={side}>
      {value && (value.portrait || value.procedural_portrait)
        ? <ViewablePortrait subject={{...value,id:person.id}} saveId={saveId} framing="plate"
            imageUrl={asset ? '/api'+path+'/'+encodeURIComponent(person.id)+'/'+side+'/'+encodeURIComponent(asset) : undefined}/>
        : <div className="chronicle-missing">{value?'Портрет не сохранён':'Нет карточки'}</div>}
      <figcaption>{side==='before'?'До перехода':'После перехода'}{value?.age!=null&&<b>{typeof value.age==='number' ? ageLabel(value.age) : value.age}</b>}</figcaption>
    </figure>;
  })}</div>;
}

function Contents({report,save,path,openCard}:{report:Report;save:Save;path:string;openCard:(id:string)=>void}) {
  const [tab,setTab]=useState<'people'|'events'>(report.people.some(p=>p.changes.length)?'people':'events');
  const [actor,setActor]=useState('');
  const [category,setCategory]=useState('');
  const [page,setPage]=useState(0);
  const date=(label:string)=>label.replace(/\b\d{4}-\d{2}-\d{2}\b/g,v=>profileDate(v,report.calendar));
  const names=new Map(report.people.map(p=>[p.id,p.name]));
  const size=tab==='people'?4:16;
  const categories=[...new Set((tab==='people'?report.people.flatMap(p=>p.changes):report.timeline).map(c=>c.category))];
  const actorOptions=report.people.filter(p=>tab==='people'?p.changes.length:report.timeline.some(e=>e.actors.includes(p.id)));
  const people=report.people.filter(p=>(!actor||actor===p.id)&&p.changes.some(c=>!category||c.category===category));
  const events=report.timeline.filter(e=>(!actor||e.actors.includes(actor))&&(!category||category===e.category));
  const count=tab==='people'?people.length:events.length;
  const pages=Math.ceil(count/size);
  const eventsPage=events.slice(page*size,(page+1)*size);
  return <>
    <div className="chronicle-period"><CalendarDays aria-hidden size={20}/><div><small>Начало периода</small>
      <strong>{date(report.start)}</strong></div><ArrowRight aria-hidden size={18}/><div><small>Фактическое окончание</small>
      <strong>{date(report.end)}</strong></div></div>
    {(report.stop||report.incomplete||report.rejected||report.unattempted||report.unknown||report.calendar_only)&&<aside className="chronicle-note">
      {report.stop&&<p>{report.failure?advanceFailure(report.failure):{boundary:'Переход остановлен у обязательной сцены.',call:'Переход остановлен для текущего звонка.',protagonist:'Требуется выбор главного героя.',decision:'Переход остановлен для решения игрока.',budget:'Оставшегося лимита недостаточно для следующего этапа.',provider_error:'Запрос к модели завершился ошибкой.',story_review:advanceReview(report.review_reason),arrival_error:'Сцена прибытия пока не завершена.'}[report.stop]}</p>}
      {report.end!==report.target&&<p>Запрошенная дата · {date(report.target)}</p>}
      {report.incomplete&&<p>Часть записей истории недоступна. Сравнение использует сохранившиеся снимки.</p>}
      {report.rejected&&<p>Часть предложенных последствий отклонена при проверке.</p>}
      {report.unknown&&<p>Для части рассмотренных возможностей исход неизвестен.</p>}
      {report.unattempted&&<p>Часть возможностей осталась без рассмотрения.</p>}
      {report.calendar_only&&<p>В этом периоде календарь и объективные процессы обновились автоматически.</p>}
    </aside>}
    {!!report.wishes?.length && <section className="chronicle-wishes" aria-label="Пожелания на период">
      <h3>Пожелания на период</h3><p>{report.wish_mode==='authored'?'Заданный сюжет':'Желаемое развитие'}</p><ul>{report.wishes.map((wish,index)=><li key={index}>
        <strong>{wish.text}</strong>
        <span>{{fulfilled:'Реализовано полностью',partial:'Реализовано частично',unfulfilled:'Не реализовано',unconfirmed:'Нет подтверждения',pending:'Ожидает продолжения'}[wish.status]}</span>
        <p>{wish.reason}</p>
      </li>)}</ul>
    </section>}
    <nav className="chronicle-tabs" aria-label="Разделы хроники">{(['people','events'] as const).map(value=>
      <button key={value} type="button" aria-pressed={tab===value} onClick={()=>{setTab(value);setPage(0);setActor('');setCategory('')}}>
        {value==='people'?<UsersRound size={17}/>:<ListTree size={17}/>}
        {value==='people'?'Персонажи':'Хронология'}</button>)}</nav>
    <div className="chronicle-filters">
      <label>Персонаж<Choice aria-label="Персонаж хроники" value={actor} onValueChange={v=>{setActor(v);setPage(0)}}>
        <option value="">Все персонажи</option>{actorOptions.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}
      </Choice></label>
      <label>Категория<Choice aria-label="Категория хроники" value={category} onValueChange={v=>{setCategory(v);setPage(0)}}>
        <option value="">Все категории</option>{categories.map(v=><option key={v} value={v}>{v}</option>)}
      </Choice></label>
    </div>
    {count===0&&<p className="chronicle-empty" role="status">{actor||category?'Для выбранных фильтров записей нет.':
      tab==='events'?'В истории периода нет доступных событий.':'В доступных карточках за этот период ничего не изменилось.'}</p>}
    {tab==='people'&&people.slice(page*size,(page+1)*size).map(p=><article className="chronicle-person" key={p.id}>
      <header><div>{p.hero&&<small>Главный герой</small>}<h3>{p.name}</h3></div>
        {save.state.characters.some(c=>c.id===p.id)&&<Button size="sm" variant="ghost" onClick={()=>openCard(p.id)}>Карточка <ArrowUpRight size={14}/></Button>}</header>
      <div className="chronicle-person-body" data-portraits-only={p.changes.every(c=>['Портрет','Возраст'].includes(c.label))}><PortraitPair person={p} saveId={save.id} path={path}/>
        <dl>{p.changes.filter(c=>!['Портрет','Возраст'].includes(c.label)&&(!category||category===c.category)).map(c=><div key={c.label}>
          <dt>{c.label}</dt><dd><Comparison row={c}/></dd>
        </div>)}</dl></div>
      {report.timeline.some(e=>e.actors.includes(p.id))&&<Button variant="ghost" size="sm"
        onClick={()=>{setTab('events');setActor(p.id);setCategory('');setPage(0)}}>События персонажа <ArrowRight size={14}/></Button>}
    </article>)}
    {tab==='events'&&<ol className="chronicle-timeline">{eventsPage.map((e,i)=><li key={page*size+i}>
      {(i===0||eventsPage[i-1].date!==e.date)&&<h3>{e.date?date(e.date):'Без точной даты'}</h3>}
      <article><small>{[e.category,...e.actors.map(id=>names.get(id)).filter(Boolean)].join(' · ')}</small>
        <p>{e.label}</p>{(e.before!=null||e.after!=null)&&<Comparison row={e}/>}
        {e.basis&&<details><summary>Основание из истории</summary><p>{e.basis}</p></details>}
      </article></li>)}</ol>}
    {pages>1&&<nav className="chronicle-pages" aria-label="Страницы хроники">
      <Button size="sm" variant="outline" disabled={!page} onClick={()=>setPage(page-1)}>Назад</Button>
      <span aria-live="polite">{page+1} / {pages}</span>
      <Button size="sm" variant="outline" disabled={page+1>=pages} onClick={()=>setPage(page+1)}>Далее</Button>
    </nav>}
  </>;
}

export function AdvanceChronicle({save,turn,close,openCharacter,opening,consume}:{opening:boolean;consume:()=>void;save:Save;turn:Turn;close:()=>void;openCharacter:(id:string)=>void}) {
  const heading=useRef<HTMLHeadingElement>(null);
  const path=`/saves/${save.id}/turns/${turn.id}/chronicle/${encodeURIComponent(turn.active_variant_id)}`;
  const [report,setReport]=useState<Report|null>(null);
  const [error,setError]=useState('');
  const [attempt,setAttempt]=useState(0);
  useEffect(()=>{
    const controller=new AbortController();
    setReport(null);setError('');
    api<Report>(path,undefined,'GET',controller.signal).then(r=>{if(!controller.signal.aborted)setReport(r)})
      .catch(e=>{if(!controller.signal.aborted)setError(e.message)});
    return ()=>controller.abort();
  },[path,attempt]);
  const [playing,setPlaying]=useState(false);
  const play=()=>{consume();setPlaying(true)};
  const loadingOpening=opening && !report && !error;
  const leave=()=>{if(loadingOpening)return;if(opening && report?.chapter)play();else close()};
  if(playing && report?.chapter) return <ChapterTransition chapter={report.chapter} finish={close}/>;
  return <Dialog open onOpenChange={open=>{if(!open)leave()}}>
    <DialogContent className="chronicle-dialog" onOpenAutoFocus={e=>{e.preventDefault();heading.current?.focus({preventScroll:true})}}>
      <header className="chronicle-heading"><span><BookOpen size={18}/> {report?.intermediate?'Промежуточная хроника':'Хроника перехода'}</span>
        <DialogTitle ref={heading} tabIndex={-1}>Что изменилось за это время</DialogTitle>
        <DialogDescription>Ход {turn.sequence} · Вариант {turn.variants.find(v=>v.id===turn.active_variant_id)?.ordinal??1}</DialogDescription>
      </header>
      <div className="chronicle-scroll">
        {error?<div role="alert"><p>{error}</p><Button variant="outline" onClick={()=>setAttempt(a=>a+1)}>Повторить загрузку</Button></div>:
          report?<Contents report={report} save={save} path={path} openCard={id=>{if(!opening)close();openCharacter(id)}}/>:<p role="status">Загружаем хронику…</p>}
      </div>
      <footer>{report?.chapter&&!opening&&<Button variant="ghost" onClick={play}>Повторить переход</Button>}
        <Button variant="outline" disabled={loadingOpening} onClick={leave}>{loadingOpening||opening&&report?.chapter?'Начать главу':report?.intermediate?'К результату перехода':'Вернуться к игре'} <ArrowRight size={16}/></Button></footer>
    </DialogContent>
  </Dialog>;
}
