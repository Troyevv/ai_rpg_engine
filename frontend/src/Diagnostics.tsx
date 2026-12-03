import {ChoiceDiagnostics, type ChoiceView} from './ChoiceDiagnostics';
import { Choice } from "@/components/ui/choice";
import type {ReactNode} from 'react';
import {SectionTabs} from "./components/ui/section-tabs";
import {useEffect,useState} from "react";
import {toast} from "sonner";
import {api,download} from "./api";
import {diagnosticFilename} from "./diagnosticFilename";
import {Button} from "./components/ui/button";
import {Dialog,DialogContent,DialogHeader,DialogTitle,DialogDescription} from "./components/ui/dialog";
import {Markdown} from "./Markdown";
import {Timing,stages} from './Timing';
interface SelectionMetadata {
 pacing?:Record<string,unknown>;
}
interface EntitySelection extends SelectionMetadata {
 mode:string;
 characters:Record<string,number>;
 character_total:number;
 character_included?:Record<string,number>;
 knowledge?:Record<string,number>;
 semantic?:Record<string,unknown>;
 entities?:{entity_type:string;entity_id:string;semantic_similarity:number|null;selection_reasons:string[];selected:boolean;included:boolean}[];
 sections:Record<string,{selected:number;included?:number;total:number}>;
 narrative_continuity:number;
 previous_player_inputs:number;
 target_context_budget:number;
 hard_context_limit:number;
 target_exceeded:boolean;
}
export interface RequestRecord {
 id:string; job_id:string; stage:string; provider:string; model:string; thinking:string; status:string; created_at:string;
 input_tokens:number|null; output_tokens:number|null; reasoning_tokens?:number|null; cached_input_tokens:number|null; cost_usd:string|null;
 response_text?:string|null; duration?:number|null; finish_reason?:string|null; max_tokens?:number|null;
 pricing:{version:string;period?:string}|null;
 diagnostics:{provider_attempt?:Record<string,unknown>;budget_plan?:{reasoning_reserve:number;requested_detail:string|null;effective_detail:string|null;reasons:string[];input_target:number;budget_mode:string;visible_target:number|null;output_allowance:number;safety_margin:number;capabilities:{source?:string};estimate_method:string;policy_version:number};provider_error?:Record<string,unknown>;selection?:SelectionMetadata|EntitySelection|null;estimated_tokens:number;overhead_tokens?:number;token_method?:string;parts:{name:string;role:string;estimated_tokens:number;content:string}[]};
 messages:{role:string;content:string}[];
}
interface Total {cost_usd:string;unknown_requests:number;input_tokens:number;output_tokens:number;cached_input_tokens:number}
interface RepairDiagnostic {repair_reason:string;repair_error_type:string;repair_error_code:string;stage:string;section?:string;index?:number;field?:string;entity?:string}
interface TurnDiagnostic {kind:string;derivations?:{section:string;index?:number;code?:string;entity:string;origin:string|null;destination:string}[];repairs?:RepairDiagnostic[];id:number;sequence:number;active_variant_id:string;job_id:string|null;timing:Record<string,number>|null;warnings:{action?:string;type?:string;code?:string;section:string;index?:number;field?:string;entity?:string;reason:string}[];requests:RequestRecord[]}
interface Accounting {history_audit?:{section:string;code:string;reason:string}[];session_id:string|null;session:Total;game:Total;world:Total;requests:RequestRecord[];turns:TurnDiagnostic[]}
const money=(value:string|null)=>value===null?"неизвестно":`$${Number(value).toFixed(6)}`;
function turnLabel(turn:TurnDiagnostic) {
 return `#${turn.sequence} · ${turn.timing?.total==null?'нет timing':turn.timing.total.toFixed(1)+' с'}`;
}
function requestLabel(request:RequestRecord) {
 return [request.created_at, stages[request.stage]||request.stage, request.model].join(' · ');
}
function RequestTotals({rows}:{rows:RequestRecord[]}){
 const sum=(key:'input_tokens'|'output_tokens'|'cached_input_tokens')=>`${rows.reduce((s,r)=>s+(r[key]??0),0).toLocaleString()}${rows.some(r=>r[key]==null)?' + неизвестно':''}`;
 return <div className="usage-grid">{[['Input',sum('input_tokens')],['Output',sum('output_tokens')],['Cache',sum('cached_input_tokens')],['LLM-вызовов',rows.length],['Стоимость',money(String(rows.reduce((s,r)=>s+Number(r.cost_usd??0),0)))+(rows.some(r=>r.cost_usd==null)?' + неизвестно':'')]].map(([k,v])=><section key={k}><span>{k}</span><strong>{v}</strong></section>)}</div>;
}
export function Diagnostics({saveId,workspaceId,jobId,open,onOpenChange,historyTools,choiceView}:{choiceView?:ChoiceView;historyTools?:ReactNode;saveId?:number;workspaceId?:string;jobId?:string;open:boolean;onOpenChange:(v:boolean)=>void}) {
 const [data,setData]=useState<Accounting|null>(null);
 const [rows,setRows]=useState<RequestRecord[]>([]);
 const [selected,setSelected]=useState('');
 const [turnId,setTurnId]=useState('');
 const [jobDetails,setJobDetails]=useState<{kind:string;timing_json?:string|null;warnings:TurnDiagnostic['warnings'];repairs?:RepairDiagnostic[]}|null>(null);
 const [tab,setTab]=useState('context');
 const [archive,setArchive]=useState<{id:number;reason:string;payload:string}[]>([]);
 const [busy,setBusy]=useState(false);
 const [exporting,setExporting]=useState(false);
 const [readVersion,setReadVersion]=useState(0);
 const [communication,setCommunication]=useState<{job:string;data:unknown}|null>(null);
 const load=async()=>{
  setBusy(true);
  try {
   if(saveId){const a=await api<Accounting>(`/saves/${saveId}/accounting`);setData(a);setRows(a.requests);setReadVersion(v=>v+1);if(jobId)setJobDetails(await api(`/jobs/${jobId}`))}
   else if(workspaceId){setRows(await api<RequestRecord[]>(`/workspaces/${workspaceId}/requests`));setData(null)}
  }catch(e){toast.error((e as Error).message)}finally{setBusy(false)}
 };
 useEffect(()=>{if(open){setData(null);setRows([]);setSelected('');setTurnId('');setJobDetails(null);setTab('context');setArchive([]);void load()}},[open,saveId,workspaceId,jobId]);
 const turns=data?.turns||[];
 const refreshes = rows.filter(r => r.stage === 'smartphone_refresh');
 const jobRows = jobId ? rows.filter(r => r.job_id === jobId) : rows;
 const group = turnId || (jobRows[0]?.stage === 'smartphone_refresh' ? 'social' : '');
 const turn = group === 'all' || group === 'social' ? undefined :
   turns.find(t => t.active_variant_id === turnId) || (jobId ? turns.find(t => t.job_id === jobId) : turns[0]);
 let filtered = turn?.requests || rows;
 if (group === 'all') filtered = rows;
 else if (group === 'social') filtered = turnId || !jobId ? refreshes : jobRows;
 else if (jobId && !turnId) filtered = jobRows;
 const timing=turn?.timing||(!turnId&&jobDetails?.timing_json?JSON.parse(jobDetails.timing_json):null);
 const warnings=turn?.warnings||(!turnId?jobDetails?.warnings:[])||[];
 const repairs=turn?.repairs||(!turnId?jobDetails?.repairs:[])||[];
 const request=filtered.find(r=>r.id===selected)||filtered[0];
 const selection=request?.diagnostics.selection;
 const entitySelection=selection && 'characters' in selection && 'sections' in selection ? selection : null;
 const attemptId=request?.job_id || turn?.job_id || jobId;
 const attemptTurn=attemptId ? turns.find(t=>t.job_id===attemptId) : undefined;
 const isLta=saveId && attemptId && (attemptTurn?.kind==='long_term' || (jobId===attemptId && jobDetails?.kind==='long_term') ||
   rows.some(r=>r.job_id===attemptId && r.stage.startsWith('long_term_')));
 async function exportAttempt() {
  if (!isLta) return;
  setExporting(true);
  try {
   const response=await fetch(`/api/saves/${saveId}/long-term/diagnostics/${encodeURIComponent(attemptId!)}?full=true`);
   if (!response.ok) {
    const error=await response.json();
    throw new Error(error.detail || 'Не удалось получить диагностику попытки.');
   }
   const label=attemptTurn ? `Ход #${attemptTurn.sequence} — ` : '';
   download(await response.blob(), `${label}Попытка LTA ${attemptId}.json`);
  } catch(e) { toast.error((e as Error).message); }
  finally { setExporting(false); }
 }
 const phoneJournal=request?.stage.startsWith('remote_') && communication?.job===request.job_id ? communication.data : undefined;
 async function exportContext() {
  if (!request) return;
  const turnName = group==='social'?'Обновления соцсети':group==='all'?'Все запросы прохождения':
    turn?turnLabel(turn):workspaceId?'Подготовка мира':'Запросы прохождения';
  const requestName = requestLabel(request);
  const owner = request.job_id ? turns.find(t=>t.job_id===request.job_id) : undefined;
  const attempts = request.job_id ? rows.filter(r=>r.job_id===request.job_id).reverse() : [request];
  setExporting(true);
  try {
   const lta = saveId && request.job_id && attempts.some(r=>r.stage.startsWith('long_term_'))
    ? await api(`/saves/${saveId}/long-term/diagnostics/${encodeURIComponent(request.job_id)}`) : undefined;
   const exported = {
    version:1, selection:{turn:turnName, request:requestName}, save_id:saveId, workspace_id:workspaceId,
    turn:owner?{id:owner.id, sequence:owner.sequence, variant_id:owner.active_variant_id, timing:owner.timing,
                warnings:owner.warnings, repairs:owner.repairs, derivations:owner.derivations}:null,
    request, communication:request.messages?.length ? phoneJournal : undefined, history_audit:data?.history_audit, long_term_advance:lta,
    attempts:attempts.map(r=>({
     id:r.id, stage:r.stage, model:r.model, status:r.status, max_tokens:r.max_tokens, finish_reason:r.finish_reason,
     input_tokens:r.input_tokens, output_tokens:r.output_tokens, duration:r.duration})),
   };
   download(JSON.stringify(exported,null,2),diagnosticFilename(turnName, requestName),'application/json;charset=utf-8');
  } catch(e) { toast.error((e as Error).message); }
  finally { setExporting(false); }
 }
 useEffect(()=>{
  let live=true;setCommunication(null);
  if(open&&saveId&&request?.stage.startsWith('remote_'))void api(`/saves/${saveId}/phone/diagnostics/${request.job_id}`).then(v=>{if(live)setCommunication({job:request.job_id,data:v})}).catch(()=>{});
  return()=>{live=false};
 },[open,saveId,request?.job_id,request?.stage]);
 return <Dialog open={open} onOpenChange={onOpenChange}><DialogContent className="settings-dialog diagnostics">
  <DialogHeader><DialogTitle>Диагностика</DialogTitle><DialogDescription>Снимки фактически отправленных запросов. Здесь есть GM-only данные и тайны мира.</DialogDescription></DialogHeader>
  <SectionTabs className="diagnostic-tabs" label="Раздел диагностики" tablist panelId="diagnostic-panel" value={tab} onChange={setTab} items={[{id:'context',label:'Контекст'},{id:'performance',label:'Производительность'},{id:'cost',label:'Расходы'},...(choiceView?[{id:'choices',label:'Варианты'}]:[]),...(historyTools?[{id:'history',label:'История и восстановление'}]:[])]}/>
  <Button variant="outline" disabled={busy} onClick={()=>void load()}>Обновить</Button>
  {!!data?.history_audit?.length&&<details className="delta-warnings"><summary>Аудит истории · ⚠ {data.history_audit.length}</summary><p>Исторические сведения неполны. Текущее состояние и сохранённые знания не отменены.</p>{data.history_audit.map((w,i)=><p key={i}><code>{w.section} · {w.code}</code><br/>{w.reason}</p>)}</details>}
  {tab!=='choices'&&turns.length>0&&<label>Ход<Choice aria-label="Ход диагностики" value={group || turn?.active_variant_id || ''} onValueChange={selectedValue => {setTurnId(selectedValue);setSelected('')}}><option value="all">Все запросы прохождения</option>{refreshes.length>0&&<option value="social">Обновления соцсети</option>}{turns.map(t=><option key={t.active_variant_id} value={t.active_variant_id}>{turnLabel(t)}</option>)}</Choice></label>}
  <div role="tabpanel" id="diagnostic-panel" aria-labelledby={`diagnostic-panel-tab-${tab}`}>
  {tab==='choices'&&saveId&&choiceView&&<ChoiceDiagnostics saveId={saveId} view={choiceView} refresh={readVersion}/>}
  {tab==='history'&&historyTools}
  {tab==='performance'&&<>
   <h3>{turn?`Ход #${turn.sequence}`:'Выбранный вариант'}</h3><Timing timing={timing}/>
   <RequestTotals rows={filtered}/>
   <p className="small">LLM памяти: {filtered.filter(r=>r.stage==='memory').length} · Narrative: {filtered.filter(r=>r.stage==='narrative').length} · Extraction: {filtered.filter(r=>r.stage==='extraction').length} · Living World: {filtered.filter(r=>r.stage.startsWith('world_simulation')).length}</p>
   {filtered.some(r=>isRepair(r.stage))?<section><h4>Причина repair</h4>{repairs.length?repairs.map((r,i)=><details key={i} open><summary>{r.stage} · {r.repair_error_code}</summary><p>{r.repair_error_type}: {r.repair_reason}</p><p>{r.section} {r.index!=null?`[${r.index}]`:''} {r.field} {r.entity}</p></details>):<p>Причина не сохранена для старого хода.</p>}</section>:<p>Repair: не выполнялся</p>}
   <RepairStatistics turns={turns}/>
   {!!turn?.derivations?.length&&<details className="delta-derivations"><summary>DERIVE · Вычислено движком (без LLM)</summary>{turn.derivations.map((d,i)=><p key={i}>{d.entity}: {d.origin??'неизвестное место'} → {d.destination}{d.code==='final_location_derived_from_scene'?' (из конечной сцены)':d.code==='initial_location_derived_from_scene'?' (из исходной сцены)':''}</p>)}</details>}
   {!!warnings.length&&<section className="delta-warnings"><h4>Предупреждения WorldState · ⚠ {warnings.length}</h4>{warnings.map((w,i)=><p key={i}><strong>{w.section}{w.index!=null?`[${w.index}]`:''} {w.entity} {w.field}</strong><br/>{w.code&&<code>{w.code} · </code>}{w.reason}<br/>{w.action==='use_revised_extraction'?'Применён исправленный результат Extraction.':w.action==='correct_field'?'Использовано каноническое значение.':w.action==='drop_record'?'Запись отброшена.':w.field?'Поле отброшено.':'Запись отброшена.'} Остальные изменения применены.</p>)}</section>}
   <h3>Последние ходы</h3><div className="diagnostic-history">{turns.slice(0,30).map(t=><button key={t.active_variant_id} aria-pressed={t===turn} onClick={()=>{setTurnId(t.active_variant_id);setSelected('')}}><strong>#{t.sequence}</strong><span>{t.timing?.total==null?'—':t.timing.total.toFixed(1)+' с'}</span><span>{t.requests.length} LLM</span><span>{money(String(t.requests.reduce((s,r)=>s+Number(r.cost_usd??0),0)))}{t.requests.some(r=>r.cost_usd==null)?' + ?':''}</span>{t.requests.some(r=>isRepair(r.stage))&&<span>repair</span>}{!!t.warnings.length&&<span>⚠ {t.warnings.length}</span>}</button>)}</div>
   {!turns.length&&<p className="muted">Сохранённых ходов пока нет.</p>}
  </>}
  {tab==='cost'&&<>
   {data&&<div className="usage-grid">{([["Текущая сессия",data.session],["Всё прохождение",data.game],["Мир: все прохождения",data.world]] as const).map(([name,v])=><section key={name}><span>{name}</span><strong>{money(v.cost_usd)}</strong><small>input {v.input_tokens} · output {v.output_tokens} · cache {v.cached_input_tokens}</small>{v.unknown_requests>0&&<small>Без стоимости: {v.unknown_requests} запросов; итог неполный</small>}</section>)}</div>}
   <p className="muted small">Стоимость по сохранённому тарифу USD, включая память, повторы и неактивные варианты. Списание провайдера может отличаться.</p>
   {saveId&&<Button variant="ghost" disabled={busy} onClick={async()=>{try{await api(`/saves/${saveId}/sessions`,{});await load()}catch(e){toast.error((e as Error).message)}}}>Начать новую сессию расходов</Button>}
   <h3>{turn?`Ход #${turn.sequence}`:'Выбранные запросы'}</h3><RequestTotals rows={filtered}/>
   <details><summary>Расходы отдельных LLM requests</summary>{filtered.map(r=><div key={r.id}><p>{stages[r.stage]||r.stage} · {r.model} · {money(r.cost_usd)}</p><small>Input {r.input_tokens??'—'} · Output {r.output_tokens??'—'} · Cache {r.cached_input_tokens??'—'}</small></div>)}</details>
  </>}
  {tab==='context'&&<>
   <label>Запрос<Choice aria-label="Запрос диагностики" value={request?.id||''} onValueChange={selectedValue => setSelected(selectedValue)}>{filtered.map(r=><option key={r.id} value={r.id}>{requestLabel(r)}</option>)}</Choice></label>
   {isLta&&<Button variant="outline" disabled={exporting||busy} onClick={()=>void exportAttempt()}>Скачать всю попытку LTA</Button>}
   {!request&&<p className="muted">Запросов пока нет. У старых ходов usage и точный контекст не восстанавливаются задним числом.</p>}
   {request&&<>
    <Button variant="outline" disabled={exporting||busy} onClick={()=>void exportContext()}>Скачать диагностику</Button>
    <p>{stages[request.stage]||request.stage} · {request.provider} / {request.model} · {request.status}</p>
    <RequestTotals rows={[request]}/>
    {request.diagnostics.budget_plan && <p className="muted small">Бюджет · {request.diagnostics.budget_plan.budget_mode==='auto'?'автоматический':'ручной'} · {request.diagnostics.budget_plan.capabilities.source} · {request.diagnostics.budget_plan.estimate_method} · резерв {request.diagnostics.budget_plan.safety_margin} · Thinking {request.diagnostics.budget_plan.reasoning_reserve}{request.diagnostics.budget_plan.visible_target ? ` · ориентир прозы ≈${request.diagnostics.budget_plan.visible_target}` : ''} · {request.diagnostics.budget_plan.reasons.join(', ')}</p>}
    <p className="muted small">Контекст: ≈{request.diagnostics.estimated_tokens} токенов · max_tokens: {request.max_tokens??'—'} · Finish: {request.finish_reason??'—'} · Время: {request.duration==null?'—':request.duration.toFixed(1)+' с'} · Thinking: {request.thinking}{(request.reasoning_tokens != null || request.thinking !== 'off') && <> · Из выходных токенов на размышления: {request.reasoning_tokens ?? 'нет данных'}</>}</p>
    <p className="muted small">Тариф: {request.pricing?.version||'неизвестен'} {request.pricing?.period||''}. {request.diagnostics.token_method||'Размер контекста оценочный; usage API выше — фактический.'}</p>
    {entitySelection&&<section aria-label="Context Selection"><h4>Context Selection · {entitySelection.mode}</h4>
     <p className="small">Персонажи: выбрано / включено / всего</p><div className="usage-grid">{Object.entries(entitySelection.characters).map(([mode,count])=><section key={mode}><span>{mode}</span><strong>{count} / {entitySelection.character_included?.[mode]??count} / {entitySelection.character_total}</strong></section>)}</div>
     <table><thead><tr><th>Данные</th><th>Выбрано / включено / всего</th></tr></thead><tbody>{Object.entries(entitySelection.sections).map(([name,v])=><tr key={name}><td>{name}</td><td>{v.selected} / {v.included??v.selected} / {v.total}</td></tr>)}</tbody></table>
     {entitySelection.knowledge&&<p>Knowledge: {Object.entries(entitySelection.knowledge).map(([k,v])=>`${k}: ${v}`).join(' · ')}</p>}
     {entitySelection.semantic&&<details><summary>Semantic retrieval · производительность</summary><pre className="context-content">{JSON.stringify(entitySelection.semantic,null,2)}</pre></details>}
     {entitySelection.entities&&<details><summary>Причины выбора сущностей</summary><table><thead><tr><th>Сущность</th><th>Similarity / reasons</th><th>Выбрано / включено</th></tr></thead><tbody>{entitySelection.entities.map(e=><tr key={`${e.entity_type}:${e.entity_id}`}><td>{e.entity_type}: {e.entity_id}</td><td>{e.semantic_similarity?.toFixed(3)??'—'} · {e.selection_reasons.join(', ')}</td><td>{e.selected?'да':'нет'} / {e.included?'да':'нет'}</td></tr>)}</tbody></table></details>}
     <p>Narrative continuity: {entitySelection.narrative_continuity} · Previous player inputs: {entitySelection.previous_player_inputs}</p>
     <p>Мягкая цель: {entitySelection.target_context_budget} · Предел входа: {entitySelection.hard_context_limit}{entitySelection.target_exceeded?' · Цель превышена для сохранения сцены':''}</p>
    </section>}
    {selection?.pacing&&<details><summary>Решения политики истории</summary><pre className="context-content">{JSON.stringify(selection.pacing,null,2)}</pre></details>}
    {request.diagnostics.provider_attempt&&request.stage.startsWith('long_term_')&&<details><summary>Диагностика запроса к модели</summary><pre className="context-content">{JSON.stringify({
      stage:request.stage, model:request.model, max_tokens:request.max_tokens, finish_reason:request.finish_reason,
      input_tokens:request.input_tokens, output_tokens:request.output_tokens, budget_plan:request.diagnostics.budget_plan,
      provider_attempt:request.diagnostics.provider_attempt},null,2)}</pre></details>}
    {request.diagnostics.provider_error&&<details open><summary>Ответ API · безопасная диагностика</summary><pre className="context-content">{JSON.stringify(request.diagnostics.provider_error,null,2)}</pre></details>}
    {phoneJournal!=null&&<details><summary>Обработка связи · журнал восстановления</summary><pre className="context-content">{JSON.stringify(phoneJournal,null,2)}</pre></details>}
    {request.response_text!=null&&<details><summary>Фактический ответ модели</summary><pre className="context-content">{request.response_text}</pre></details>}
    {request.messages.map((m,i)=><details key={i}><summary>{i+1}. {request.diagnostics.parts?.[i]?.name||m.role} · ≈{request.diagnostics.parts?.[i]?.estimated_tokens??'—'} токенов</summary><pre className="context-content">{m.content}</pre></details>)}
   </>}
   {saveId&&<><Button variant="ghost" onClick={async()=>{try{setArchive(await api(`/saves/${saveId}/archive`))}catch(e){toast.error((e as Error).message)}}}>Показать архив откатов</Button>{archive.map(r=>{const p=JSON.parse(r.payload);return <details key={r.id}><summary>Ход {p.sequence} · {r.reason}</summary><div className="player-action">{p.user_text}</div><Markdown text={p.assistant_text}/></details>})}</>}
  </>}
  </div>
 </DialogContent></Dialog>
}

const isRepair=(stage:string)=>stage==='extraction_repair'||stage==='world_simulation_repair';
function RepairStatistics({turns}:{turns:TurnDiagnostic[]}){
 const recent=turns.slice(0,30);
 const repaired=recent.filter(t=>t.requests.some(r=>isRepair(r.stage))).length;
 const unknown=recent.filter(t=>!t.requests.length).length;
 const reasons:Record<string,number>={},sanitized:Record<string,number>={};
 for(const t of recent){
  for(const request of t.requests.filter(r=>isRepair(r.stage))){
   const code=t.repairs?.find(r=>r.stage===request.stage)?.repair_error_code||'unknown';
   reasons[code]=(reasons[code]||0)+1;
  }
  for(const w of t.warnings.filter(w=>w.type==='sanitized_delta')){const code=w.code||'legacy_warning';sanitized[code]=(sanitized[code]||0)+1;}
 }
 const known=recent.length-unknown;
 return <details><summary>Статистика extraction · последние {recent.length} ходов</summary><p>Ходов: {recent.length} · Без repair: {known-repaired} · С repair: {repaired} · Нет данных: {unknown}</p><p>Repair rate: {known?`${(100*repaired/known).toFixed(1)}%`:'—'} (по ходам с сохранёнными запросами)</p><h4>Причины LLM repair</h4>{Object.entries(reasons).map(([code,n])=><p key={code}>{code}: {n}</p>)}<h4>Deterministic sanitization (без LLM)</h4>{Object.entries(sanitized).map(([code,n])=><p key={code}>{code}: {n}</p>)}</details>;
}
