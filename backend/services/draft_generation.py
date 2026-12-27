"""Structured preparation using the existing provider, accounting and job lifecycle."""
import json
import hashlib
from backend.services import draft_world as domain
from backend.services.usage import tracked_stream



def idea_text(repo,job,config):
    if '_draft_source' in config:
        if not config['_draft_source'].strip():raise ValueError('Опиши мир или сначала создай сценарий.')
        return 'Исходная идея пользователя (высший приоритет):\n'+config['_draft_source']
    instructions=('Исходная идея пользователя (высший приоритет):\n'+config['_draft_input']) if config['_draft_input'].strip() else ''
    if config.get('_use_idea'):
        scenario=repo.workspace(job['workspace_id'])['idea'].strip()
        if not scenario:raise ValueError('Сначала создай сценарий в режиме Сценариста.')
        instructions+='\nСценарная концепция для творческого завершения в полноценный мир:\n'+scenario
    return instructions


def messages_for(repo,job,config):
    task=config['_draft_task'];wid=job['workspace_id']
    if task=='world':
        instructions=idea_text(repo,job,config)
        from backend.services.world_creation_settings import CreationSettings, authoring_settings
        settings=CreationSettings.model_validate(config.get('_creation_settings',{}))
        instructions+='\nНастройки мира (явные поля календаря/начала приоритетны над идеей; остальные не переопределяют факты идеи): '+json.dumps(authoring_settings(settings.model_dump(exclude_none=True)),ensure_ascii=False)
        if settings.communication is not None:instructions+='\nТехнологии связи communication заданы явно: не меняй каналы, доставку и дату по жанру или эпохе. author_note — антураж, не разрешение включить канал.'
        instructions+='\nЧисла core_npcs и secondary_npcs приблизительны и включают заданных автором NPC. Сохрани их всех, даже если их больше. Выразительность меняет подачу.'
        instructions+='\nПропускай необязательные пустые defaults и производные поля. Сохрани метаданные Motivation, факты, биографии и тайны.'
        instructions+='\nДополни исходную идею до готового к игре мира.'
        from backend.services.draft_initial import prompt_schema, compact_schema, SECRET_AUTHORING_RULES
        from backend.repositories.documents import ROOT, is_builtin_prompt
        name='draft_world_prompt.md'
        selected=config['_prompts'][name]['content']
        author_prompt=(ROOT/name).read_text(encoding='utf-8') if is_builtin_prompt(name,selected) else selected
        schema=prompt_schema(initial_portraits=True)
        actor=schema['properties']['world']['properties']['characters']['additionalProperties']
        actor['properties'].update(twin_group={'type':'string'},birth_date_unknown={'type':'boolean'})
        system=(author_prompt+'\nФормат ответа задаёт текущая схема ниже.\n'+SECRET_AUTHORING_RULES
                +'\nportrait_traits описывает доступные изображаемые признаки Внешности с учётом роли, возраста и одежды. Пропусти тайны и неизвестные черты. Для nonhuman пропусти portrait_traits при любом облике. Выбери campaign.portrait_profile по эпохе.'
                +'\n\nКаноническая JSON Schema WorldState:\n'
                +json.dumps(compact_schema(schema, dense=True),ensure_ascii=False,separators=(',',':')))
        return [{'role':'system','content':system},
                {'role':'user','content':instructions}]
    draft=repo.draft(wid,author=True);state=draft['state']
    if not state:raise ValueError('Сначала создай черновик.')
    target=config['_draft_target'];item=domain.entity(state,target['kind'],target['id'])
    system=('Ты редактор RPG. Верни ровно JSON {"value": новое значение}. Никаких других ключей. '
            'Сохрани explicit данные и тип значения. Не изменяй соседние поля, отношения, знания или IDs. '
            'Учитывай пользовательскую инструкцию. Если инструкции нет — предложи новый подходящий вариант.')
    if task=='character':
        from backend.services.world import CARD_FIELDS
        system+=(' value содержит только name, aliases, fields карточки. В fields верни все постоянные поля: '
                 +', '.join(CARD_FIELDS)+'. Стиль общения должен быть пригоден для написания узнаваемых реплик. '
                 'Сохрани дополнительные поля карточки, если они есть. ID и динамическое состояние мира неизменны.')
    else:system+=' Изменяется только поле '+target['field']+'.'
    if task=='field':
        system+=' Если инструкция касается отдельной детали, измени только её; дословно сохрани остальные сведения выбранного поля. Не сокращай описание и не придумывай несвязанные изменения.'
    system+=' Учитывай установленную природу и доступный облик. Неговорящему существу сохрани его способ общения. Не подставляй человеческую анатомию, пол или возраст.'
    deps=domain.dependencies(state,target['kind'],target['id'])
    related=[state['world'][d['kind']][d['id']] for d in deps if d['kind'] in state['world'] and d['id'] in state['world'][d['kind']]][:15]
    payload={'campaign':state['campaign'],'entity':item,'related':related,'instruction':config['_draft_input']}
    if target['kind'] in ('actor','character'):
        payload['character_profile'] = state['world']['characters'].get(target['id'], {}).get('nature')
    if task=='field':
        field=target['field']
        payload['current_value']=item.get('fields',{}).get(field[7:]) if field.startswith('fields.') else item.get(field)
        payload['card']=next((c for c in state['characters'] if c['id']==target['id']),None)
    if task=='field' and target['kind']=='actor' and target['field']=='birth_date':
        from backend.runtime_v3.models import Character
        system+=' Для birth_date null можно заменить творчески выбранной датой по схеме, если автор явно просит дополнить поле. Сохрани точный возраст; проверь его на текущую дату мира с учётом anchor и минут. При относительном календаре или приблизительном возрасте не выдумывай точность. Явные ограничения автора приоритетны.'
        payload.update(field_schema=Character.model_json_schema()['properties']['birth_date'],world_clock=state['world_clock'],
                       card=next((c for c in state['characters'] if c['id']==target['id']),None))
    return [{'role':'system','content':system},{'role':'user','content':json.dumps(payload,ensure_ascii=False)}]


def decode_result(text,state,config):
    from backend.services.draft_response import strict_loads
    try:value=strict_loads(text)
    except ValueError as exc:raise ValueError('Модель вернула незавершённый или некорректный JSON. Предыдущая версия сохранена.') from exc
    if config['_draft_task']=='world':
        from backend.services.draft_initial import validate_generated_input
        validate_generated_input(value)
        return domain.prepare(value)
    if not isinstance(value,dict) or set(value)!={'value'}:raise ValueError('Для поля разрешён только объект {value: ...}.')
    target=config['_draft_target']
    if config['_draft_task']=='character':
        card=value['value']
        if not isinstance(card,dict) or set(card)!={'name','aliases','fields'}:raise ValueError('Некорректная карточка: разрешены name, aliases, fields.')
        from backend.services.world import CARD_FIELDS
        if not isinstance(card['fields'],dict) or not set(CARD_FIELDS)<=card['fields'].keys():
            raise ValueError('Перегенерация должна вернуть все постоянные поля карточки.')
        fields=card
    else:
        fields={target['field']:value['value']}
    from backend.services.draft_changes import apply_proposal
    from backend.services.draft_initial import escape
    from backend.repositories.drafts import candidate_hash
    kind=target['kind']
    if kind in ('character','location'):
        section='characters' if kind=='character' else 'locations'
        base='/'+section+'/'+escape(target['id'])
    elif kind=='campaign':
        base='/campaign'
    elif kind in domain.GROUPS:
        base='/world/'+domain.GROUPS[kind]+'/'+escape(target['id'])
    else:
        raise ValueError('Служебный контекст недоступен для AI-редактирования.')
    item=domain.entity(state,kind,target['id'])
    changes=[]
    for field,new in fields.items():
        if field.startswith('fields.') and kind=='character':
            name=field[7:]
            owner=item['fields']
            path=base+'/fields/'+escape(name)
        else:
            name=field
            owner=item
            path=base+'/'+escape(name)
        changes.append(dict(path=path,op='replace' if name in owner else 'add',value=new,reason='Адресная правка.'))
    packet=dict(candidate_hash=candidate_hash(state),changes=changes,rationale='Предложение к выбранному полю.')
    validated,normalized=apply_proposal(state,json.dumps(packet),editing=True)
    # A legacy world's normalized projections may differ outside this target.
    # Publish only the checked field values, keeping its unrelated records verbatim.
    from copy import deepcopy
    from backend.services.draft_completeness import pointer
    trial=deepcopy(state)
    paths=trial.setdefault('authoring',{}).setdefault('manual_paths',[])
    for change in normalized['changes']:
        path=change['path']
        parent,key=path.rsplit('/',1)
        pointer(trial,parent)[key.replace('~1','/').replace('~0','~')]=pointer(validated,path)
        if path not in paths:paths.append(path)
    trial=domain.prepare(trial)
    from backend.services.draft_review_actions import accept_calendar_updates
    accept_calendar_updates(state,trial)
    return trial


def finish_scoped(repo,jid,result,original,config):
    from backend.services.draft_response import strict_loads
    state=decode_result(result,original,config)
    report=domain.validate(state)
    if report['errors']:raise ValueError('; '.join(report['errors']))
    repo.finish_field_preview(jid,strict_loads(result)['value'],report['warnings'])


def review_signature(messages, config):
    from backend.services.draft_completeness import CONTRACT_VERSION, RECOVERY_POLICY
    from backend.services.draft_response import REVIEW_POLICY, review_config
    effective=review_config(config)
    return hashlib.sha256(json.dumps([messages,CONTRACT_VERSION,RECOVERY_POLICY,REVIEW_POLICY,{k:effective.get(k) for k in ('provider','model','thinking','temperature','max_tokens','context_length','_draft_stage_output_limits','_model_capabilities')}],ensure_ascii=False,sort_keys=True).encode()).hexdigest()


def run(preparation,jid,config,api_key,handle,loaded,stream_fn):
    from backend.repositories.drafts import candidate_hash
    from backend.services.draft_response import response, strict_loads, review_config
    from backend.services import draft_initial, draft_repair, draft_completeness
    repo=preparation.repo;job=repo.preparation_job(jid)
    original=repo.draft(job['workspace_id'],author=True)['state']
    context=config['context_length']
    if loaded: context=min(context,int(loaded.get('config',{}).get('context_length') or context))
    advisory_policy=False
    stage='draft_'+config['_draft_task']
    def opened(stream):
        handle.stream=stream
        if handle.cancel.is_set():stream.close()
    def generate(messages,limit):
        effective=review_config(config) if stage=='draft_world_validation' and not advisory_policy else config
        structured=effective['provider']=='deepseek' and not any(m['role']=='assistant' for m in messages)
        return tracked_stream(repo,stream_fn,jid,stage,effective,messages,model=effective['model'],provider=effective['provider'],api_key=api_key,
            temperature=effective['temperature'],max_tokens=limit,require_complete=True,cancel_event=handle.cancel,on_stream=opened,
            **({'response_format':{'type':'json_object'}} if structured else {}))
    if config['_draft_task']!='world':
        repo.draft_phase(jid,'editing',reset_progress=True)
        journal=json.loads(job.get('response_journal') or '{}')
        messages=journal.get('messages')
        if messages is None:
            messages=messages_for(repo,job,config)
            journal['messages']=messages
            repo.save_response_journal(jid,journal)
        result=response(repo,jid,journal,stage,messages,config,context,generate,handle.cancel)
        if result is None or handle.cancel.is_set():return
        finish_scoped(repo,jid,result,original,config)
        return
    journal=json.loads(job.get('response_journal') or '{}')
    repo.draft_phase(jid,'world')
    if 'generation_contract' not in journal:
        from pathlib import Path
        bundled=(Path(__file__).resolve().parents[2]/'prompts/draft_world_prompt.md').read_text()
        legacy = bool(journal.get('messages') or journal.get('responses') or 'candidate_text' in journal)
        journal['generation_contract']={'version':'legacy' if legacy else 6,
            'portrait_version':1 if legacy else 3,
            'prompt_contract':'bundled' if config['_prompts']['draft_world_prompt.md']['content']==bundled else 'custom_unverified',
            'prompt_sha256':hashlib.sha256(config['_prompts']['draft_world_prompt.md']['content'].encode()).hexdigest()}
        if not legacy:
            from backend.repositories.documents import is_builtin_prompt
            chosen=config['_prompts']['draft_world_prompt.md']
            builtin=is_builtin_prompt('draft_world_prompt.md',chosen['content'])
            contract=journal['generation_contract']
            contract.update(audit_policy=2, prompt_version_id=chosen.get('id'),
                prompt_contract=('historical_builtin' if builtin and chosen['content']!=bundled else contract['prompt_contract']),
                effective_prompt_sha256=hashlib.sha256((bundled if builtin else chosen['content']).encode()).hexdigest())
    advisory_policy=journal['generation_contract'].get('audit_policy')==2
    if 'messages' not in journal:
        parts=journal.get('responses',{}).get('world',{}).get('parts',[])
        first=parts[0].get('request_id') if parts else None
        recorded=repo.preparation_request_messages(jid,first) if first and hasattr(repo,'preparation_request_messages') else None
        journal['messages']=recorded or messages_for(repo,job,config)
    messages=journal['messages']
    input_hash=hashlib.sha256(json.dumps(messages,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    binding=dict(job_id=jid,input_hash=input_hash)
    if journal.get('binding',binding)!=binding:raise ValueError('Ответ принадлежит другому заданию или входу.')
    journal['binding']=binding
    # A preflight rejection has no provider outcome to recover, but must retain
    # the original request so Resume can use a larger configured context.
    repo.save_response_journal(jid,journal)
    result=response(repo,jid,journal,'world',messages,config,context,generate,handle.cancel)
    if result is None:return
    recovered_candidate='candidate_text' in journal
    result=journal.get('candidate_text',result)
    epoch=journal.get('recovery_epoch',0)
    patch_failure=None
    max_repairs=1 if advisory_policy else 2
    for attempt in range(max_repairs+1):
        if handle.cancel.is_set():return
        repo.draft_phase(jid,'validating')
        try:
            raw=strict_loads(result)
            if not recovered_candidate and journal['generation_contract']['version'] != 'legacy':
                draft_initial.validate_generated_input(raw)
            if isinstance(raw,dict):
                if not recovered_candidate:
                    raw.pop('portrait_world_id',None)
                    if journal['generation_contract'].get('portrait_version') == 3:
                        raw['portrait_world_id']=jid
                    raw['creation_settings']=config.get('_creation_settings',{})
                    raw.pop('authoring',None)  # Model cannot mint server provenance.
                    actors=raw.get('world',{}).get('characters',{}) if isinstance(raw.get('world'),dict) else {}
                    from backend.services.draft_intake import birth_hints, motivations
                    for actor in (actors.values() if isinstance(actors,dict) else []):
                        if isinstance(actor,dict):
                            for reserved in ('birth_date_provenance','procedural_portrait','portraits','portrait_mode'):
                                actor.pop(reserved,None)
                            birth_hints(actor)
                        if isinstance(actor,dict) and isinstance(actor.get('birth_provenance'),dict) and actor['birth_provenance'].get('source') in ('manual','authoring_automatic'):
                            actor['birth_provenance'].pop('source')
                    raw=motivations(raw)
                    if advisory_policy and isinstance(raw.get('world'),dict):
                        from backend.services.draft_intake import private_fact_metadata
                        omitted=private_fact_metadata(raw['world'])
                        if omitted: journal['private_fact_warnings']=omitted
                else:raw.setdefault('creation_settings',config.get('_creation_settings',{}))
                from backend.services.communication_profile import apply_explicit
                if not (recovered_candidate and advisory_policy):raw=apply_explicit(raw)
                from backend.services.draft_calendar import complete
                if not (recovered_candidate and advisory_policy):raw=complete(raw, config.get('_draft_source',config.get('_draft_input','')), seed=jid)
                if not recovered_candidate:
                    schedules=raw.get('world',{}).get('scheduled_events',{}) if isinstance(raw.get('world'),dict) else {}
                    for event in (schedules.values() if isinstance(schedules,dict) else []):
                        if isinstance(event,dict):
                            event['time_semantics']='explicit'
                            if event.get('time_reference_minute') is None:event['time_reference_minute']=raw['world_clock']['minute']
            state,report=draft_initial.inspect_candidate(raw,portrait_version=journal['generation_contract'].get('portrait_version',2))
            cosmetic=[d for d in report.get('semantic_warnings',[]) if d.get('category')=='portrait_traits']
            if cosmetic: journal['portrait_warnings']=cosmetic
            errors=report['diagnostics']
            # Resume must reuse the exact versioned candidate and review signature.
            if not errors and journal['generation_contract'].get('portrait_version', 1) in (2,3):
                from backend.services.draft_portraits import initialize
                initialize(state, version=journal['generation_contract']['portrait_version'])
            if isinstance(state,dict):
                result=json.dumps(state,ensure_ascii=False)
                recovered_candidate=True
                journal['candidate_text']=result;repo.save_response_journal(jid,journal)
                if not patch_failure:repo.save_draft_candidate(jid,state,errors,review=dict(status='not_started',issues=[],contract_version=draft_completeness.CONTRACT_VERSION),epoch=epoch)
        except (ValueError,TypeError,KeyError) as exc:
            errors=exc.errors if isinstance(exc,draft_initial.DraftErrors) else [dict(path='/',category='validation',message=str(exc))]
            if any(e.get('category')=='player_agency' for e in errors):
                journal['candidate_text']=json.dumps(raw,ensure_ascii=False)
                repo.save_response_journal(jid,journal)
                repo.save_draft_candidate(jid,raw,errors,review=dict(status='not_started',issues=[]),epoch=epoch)
        if not errors and journal['generation_contract']['version'] == 6:
            from backend.services import draft_creative
            stage='draft_world_creative'
            repo.draft_phase(jid,'developing',reset_progress=True)
            def creative_call(slot, request_messages):
                nonlocal stage
                stage='draft_world_creative_repair' if slot.startswith('creative_correction_') else 'draft_world_creative'
                repo.draft_phase(jid,'retrying' if slot.startswith('creative_correction_') else 'developing')
                return response(repo,jid,journal,slot,request_messages,config,context,generate,handle.cancel)
            try:
                state=draft_creative.develop(state,messages[-1]['content'],journal,creative_call,
                                             lambda:repo.save_response_journal(jid,journal),
                                             request_key=candidate_hash([context,{k:config.get(k) for k in ('provider','model','thinking','temperature','max_tokens','_draft_stage_output_limits','_model_capabilities')}]))
            except ValueError:
                # Rejected optional proposals never replace a valid base world.
                # Transport/budget failures and cancellation keep their recovery
                # semantics; only a recorded validation rejection is optional.
                if journal.get('pending') or handle.cancel.is_set() or journal.get('creative',{}).get('status')!='rejected':
                    raise
                base,base_report=draft_initial.inspect_candidate(state)
                if base_report['errors']:raise
                state=base
            if state is None:return
            result=journal['candidate_text']
            repo.save_draft_candidate(jid,state,[],review=dict(status='not_started',issues=[]),epoch=epoch)
        if not errors and advisory_policy:
            stage='draft_world_validation'
            repo.draft_phase(jid,'reviewing',reset_progress=True)
            def read_once(slot, request_messages):
                return response(repo,jid,journal,slot,request_messages,config,context,generate,handle.cancel)
            notes=draft_completeness.read_advisory(state,messages[-1]['content'],journal,read_once)
            if notes is None or handle.cancel.is_set():return
            repo.save_response_journal(jid,journal)
            repo.save_draft_candidate(jid,state,[],review=notes,epoch=epoch)
            break
        if not errors:
            review_meta=dict(status='running',contract_version=draft_completeness.CONTRACT_VERSION,issues=[])
            if not patch_failure:repo.save_draft_candidate(jid,state,[],review=review_meta,epoch=epoch)
            repo.draft_phase(jid,'reviewing',reset_progress=True)
            stage='draft_world_validation'
            review_messages=draft_completeness.messages(state,messages[-1]['content'])
            signature=review_signature(review_messages,config)
            review_meta['signature']=signature
            from backend.services.draft_review_recovery import obtain
            def review_call(slot, request_messages):
                return response(repo,jid,journal,slot,request_messages,review_config(config),context,generate,handle.cancel)
            try:
                issues=obtain(state,review_messages,signature,journal,review_call,lambda:repo.save_response_journal(jid,journal))
            except (ValueError,TypeError,KeyError,IndexError) as exc:
                partial=journal.get('review_failures',[{}])[-1].get('partial_issues',[]) if journal.get('review_failures') else []
                repo.save_draft_candidate(jid,state,[],review=dict(review_meta,status='failed',reason=str(exc),issues=partial),epoch=epoch)
                raise
            if issues is None:return
            errors=[e for e in issues if e.get('severity','blocker')=='blocker']
            if not patch_failure:repo.save_draft_candidate(jid,state,errors,review=dict(review_meta,status='completed',issues=issues),epoch=epoch)
            if not errors:break
            result=json.dumps(state,ensure_ascii=False)
        journal['errors']=errors;repo.save_response_journal(jid,journal)
        if attempt==max_repairs:raise ValueError('Исправление структуры не завершено. Ответ сохранён. '+str(errors))
        # A rejected trial remains uncommitted. Its newly revealed diagnostics
        # join the next bounded request against the original candidate, so the
        # model can resubmit a coherent patch rather than repeat the old scope.
        if patch_failure and patch_failure.get('trial'):
            errors=errors+[e for e in patch_failure['trial']['after'] if e not in errors]
        repair,paths=draft_repair.request(result,errors,author_context=messages[-1]['content'])
        if patch_failure:repair.append(dict(role='user',content=json.dumps(patch_failure,ensure_ascii=False)))
        repo.draft_phase(jid,'retrying');stage='draft_world_repair'
        repair_input_hash=hashlib.sha256(result.encode()).hexdigest()
        repair_signature=hashlib.sha256(json.dumps([draft_completeness.CONTRACT_VERSION,repair_input_hash,repair],ensure_ascii=False,sort_keys=True).encode()).hexdigest()
        slot=f'repair_{repair_signature}_{epoch}_{attempt}'
        if any(item.get('input_hash')==repair_input_hash and item.get('contract_version')==draft_completeness.CONTRACT_VERSION and item.get('policy')==draft_completeness.RECOVERY_POLICY for item in journal.get('no_progress',[])):
            raise ValueError('Автоматическое исправление не дало прогресса. Кандидат сохранён; стратегия для текущей версии исчерпана.')
        reply=response(repo,jid,journal,slot,repair,config,context,generate,handle.cancel)
        if reply is None:return
        try:
            updated=draft_repair.apply(result,reply,paths)
            if recovered_candidate:
                before_contacts=strict_loads(result).get('world',{}).get('contacts',{})
                after_contacts=strict_loads(updated).get('world',{}).get('contacts',{})
                if before_contacts != after_contacts:
                    raise ValueError('Телефонная книга не входит в коррекцию модели.')
            if paths is not None and strict_loads(updated)==strict_loads(result):
                journal.setdefault('no_progress',[]).append(dict(input_hash=repair_input_hash,slot=slot))
                repo.save_response_journal(jid,journal)
                raise draft_repair.NoProgress('Исправление не изменило кандидат. Повтор одинакового запроса остановлен.')
            history=journal.setdefault('repair_progress',{})
            from backend.services.draft_completeness import pointer
            if paths is not None:
                old_value=strict_loads(result);new_value=strict_loads(updated)
                changes=[]
                for path in paths:
                    def fingerprint(value):
                        try:item=pointer(value,path)
                        except (KeyError,IndexError,TypeError):return '<missing>'
                        if isinstance(item,str):item=' '.join(item.split())
                        return json.dumps(item,sort_keys=True,ensure_ascii=False)
                    before,after=fingerprint(old_value),fingerprint(new_value)
                    if before==after:continue
                    key=path
                    prior=history.get(key) or next((v for k,v in history.items() if k.endswith(':'+path)),[before])
                    if after in prior:raise draft_repair.NoProgress('Цикл значений '+path+'; последний принятый кандидат сохранён.')
                    changes.append((key,prior+[after]))
                if not changes:raise draft_repair.NoProgress('Исправление изменило только оформление; содержательного прогресса нет.')
                for key,values in changes:history[key]=values
            result=updated
            patch_failure=None
            journal['candidate_text']=result;repo.save_response_journal(jid,journal)
        except draft_repair.NoProgress as exc:
            if attempt==0:
                patch_failure=dict(rejected_response=reply,error=str(exc),instruction='Предыдущий пакет не дал содержательного прогресса. Исправь именно диагностированное противоречие в прежнем scope; косметические изменения не подходят.')
                journal.setdefault('repair_failures',[]).append(dict(slot=slot,**patch_failure))
                repo.save_response_journal(jid,journal)
                continue
            journal.setdefault('no_progress',[]).append(dict(input_hash=repair_input_hash,slot=slot,contract_version=draft_completeness.CONTRACT_VERSION,policy=draft_completeness.RECOVERY_POLICY))
            repo.save_response_journal(jid,journal)
            raise
        except ValueError as invalid_patch:
            patch_failure=dict(rejected_response=reply,error=str(invalid_patch),instruction='Исправь формат patch, сохрани требуемые исправления и разрешённые пути.')
            if isinstance(invalid_patch,draft_repair.RejectedTrial):patch_failure['trial']=invalid_patch.details
            journal.setdefault('repair_failures',[]).append(dict(slot=slot,**patch_failure))
            repo.save_response_journal(jid,journal)
            if attempt==1:raise ValueError('Две попытки исправления исчерпаны. '+str(invalid_patch)) from invalid_patch

    if handle.cancel.is_set():return
    from backend.services import draft_quality
    def quality_call(slot, request_messages, request_stage):
        nonlocal stage
        stage=request_stage
        repo.draft_phase(jid,'improving' if request_stage=='draft_world_quality' else 'reviewing')
        effective=review_config(config) if request_stage=='draft_world_validation' else config
        if request_stage=='draft_world_validation':slot+='_'+review_signature(request_messages,config)
        return response(repo,jid,journal,slot,request_messages,effective,context,generate,handle.cancel)
    enhanced, quality_issues=(state,None) if journal['generation_contract']['version']==6 else draft_quality.complete(state,issues,messages[-1]['content'],journal,quality_call)
    if handle.cancel.is_set():
        repo.save_response_journal(jid,journal);return
    if quality_issues is not None:
        state,report=draft_initial.inspect_candidate(enhanced)
        journal['candidate_text']=json.dumps(state,ensure_ascii=False)
        signature=review_signature(draft_completeness.messages(state,messages[-1]['content']),config)
        journal.setdefault('accepted_reviews',{})[signature]=quality_issues
        review_meta['signature']=signature
        repo.save_draft_candidate(jid,state,[],review=dict(review_meta,status='completed',issues=quality_issues),epoch=epoch)
    repo.save_response_journal(jid,journal)
    repo.draft_phase(jid,'saving');repo.finish_draft_job(jid,state,epoch=epoch)
