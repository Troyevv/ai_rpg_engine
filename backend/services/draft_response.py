"""Bounded, lossless JSON transport for the existing draft request.

The journal lives on preparation_jobs. A pending request has an unknown outcome
until its stream and accounting finish; it is never automatically replayed.
"""
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
import math
import re
from context_builder import estimate
from llm import OutputLimitReached, ProviderHTTPError

MAX_FRAGMENTS = 5
CONTINUE = ('Продолжи тот же JSON строго с места остановки. Не начинай объект заново, '
            'не повторяй уже выведенный текст и не изменяй ранее созданные данные. '
            'Верни только недостающую часть без Markdown и пояснений.')


class TransportError(ValueError):
    def __init__(self, message, diagnostic=None):
        super().__init__(message)
        self.diagnostic = diagnostic


HTTP_REASONS = {
    'json_instruction_required': 'В запросе JSON-режима отсутствует явная инструкция вернуть JSON.',
    'context_limit': 'Запрос превышает контекст модели.',
    'output_limit': 'Провайдер отклонил лимит ответа.',
    'model_unavailable': 'Указанная модель недоступна.',
    'incompatible_parameters': 'Провайдер отклонил сочетание параметров запроса.',
    'unclassified_rejection': 'Причина отказа не распознана; подробности сопоставляются по номеру запроса.',
}



REVIEW_POLICY = 1

EMPTY_MESSAGES = {
    'reasoning_budget_exhausted':'Лимит ответа исчерпан на reasoning; JSON-отчёт не получен.',
    'empty_output_limit':'Достигнут лимит ответа без видимого текста; расход reasoning неизвестен.',
    'provider_empty_response':'Провайдер завершил запрос без видимого текста.',
}


def public_diagnostic(failure):
    """Only server-authored transport messages may cross the player projection."""
    code=(failure or {}).get('code')
    if code == 'provider_http_rejection':
        status=failure.get('http_status')
        if type(status) is not int or not 400 <= status <= 599:return None
        reason=failure.get('reason')
        if reason not in HTTP_REASONS:reason='unclassified_rejection'
        request_id=failure.get('request_id')
        if not isinstance(request_id,str) or not re.fullmatch(r'[0-9a-f]{32}',request_id):request_id=None
        received=failure.get('received_text') is True
        message=f'Провайдер отклонил запрос: HTTP {status}. '+HTTP_REASONS[reason]
        message+=' Полученный текст сохранён.' if received else ' Текст ответа не получен.'
        if request_id is not None:message+=f' Запрос №{request_id}.'
        return dict(code=code,http_status=status,reason=reason,request_id=request_id,received_text=received,message=message)
    if code not in EMPTY_MESSAGES:return None
    return dict(code=code,message=EMPTY_MESSAGES[code]+' Ответ и расход сохранены; автоматический повтор запрещён.')


def review_config(config):
    """Review needs a typed report, not a hidden chain sharing its output budget.

    Job provider/model remain pinned. This versioned stage policy also applies
    to old jobs; old response slots are retained, never overwritten.
    """
    return dict(config, thinking='off')


def empty_diagnostic(part):
    usage = part.get('usage') or {}
    reasoning = (usage.get('completion_tokens_details') or {}).get('reasoning_tokens')
    length = (part.get('provider_finish_reason') or part.get('finish_reason')) == 'length'
    code = 'reasoning_budget_exhausted' if length and isinstance(reasoning, int) and reasoning > 0 else 'empty_output_limit' if length else 'provider_empty_response'
    return public_diagnostic(dict(code=code))


class _Incomplete(Exception):
    pass


def prefix_complete(text, schema=None):
    """Validate JSON grammar without completing strings/containers or discarding bytes."""
    i, n = 0, len(text)
    def whitespace():
        nonlocal i
        while i < n and text[i] in ' \t\r\n': i += 1
    def need():
        if i >= n: raise _Incomplete
    def string():
        nonlocal i
        i += 1
        while True:
            need(); ch = text[i]; i += 1
            if ch == '"': return
            if ord(ch) < 32: raise TransportError('Недопустимый символ внутри JSON-строки.')
            if ch == '\\':
                need(); ch = text[i]; i += 1
                if ch == 'u':
                    for _ in range(4):
                        need()
                        if text[i] not in '0123456789abcdefABCDEF': raise TransportError('Повреждён Unicode escape.')
                        i += 1
                elif ch not in '"\\/bfnrt': raise TransportError('Повреждён escape JSON-строки.')
    def child_schema(node, key):
        if not node:return None
        if 'anyOf' in node:
            node=next((x for x in node['anyOf'] if x.get('type')=='object'),{})
        props=node.get('properties',{})
        if key in props:return props[key]
        extra=node.get('additionalProperties')
        if isinstance(extra,dict):return extra
        if props or extra is False:raise TransportError('Неверная вложенность: неизвестный ключ '+key)
        return None
    def value(depth=0, node=None):
        nonlocal i
        if depth > 100: raise TransportError('Слишком глубокая вложенность JSON.')
        whitespace(); need(); ch = text[i]
        if node:
            kinds=[node.get('type')]+[x.get('type') for x in node.get('anyOf',[])]
            expected=[t for x in kinds if x for t in (x if isinstance(x,list) else [x])]
            actual='object' if ch=='{' else 'array' if ch=='[' else 'string' if ch=='"' else 'null' if ch=='n' else 'boolean' if ch in 'tf' else 'number'
            if expected and actual not in expected and not (actual=='number' and 'integer' in expected):
                raise TransportError('Неверная вложенность: ожидался '+str(expected))
        if ch == '"': string(); return
        if ch in '{[':
            close = '}' if ch == '{' else ']'; is_object = ch == '{'; i += 1; keys=set()
            whitespace(); need()
            if text[i] == close: i += 1; return
            while True:
                whitespace(); need()
                if is_object:
                    if text[i] != '"': raise TransportError('Ожидался ключ JSON-объекта.')
                    start=i;string();key=json.loads(text[start:i])
                    if key in keys:raise TransportError('Повтор JSON-ключа: '+key)
                    keys.add(key);child=child_schema(node,key)
                    whitespace(); need()
                    if text[i] != ':': raise TransportError('Ожидалось двоеточие JSON.')
                    i += 1
                value(depth+1,child if is_object else (node or {}).get('items')); whitespace(); need()
                if text[i] == close: i += 1; return
                if text[i] != ',': raise TransportError('Повреждена граница JSON: ожидалась запятая.')
                i += 1
        if ch in '-0123456789':
            start = i
            while i < n and text[i] in '-+0123456789.eE': i += 1
            token = text[start:i]
            if not re.fullmatch(r'-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?',token):
                if i == n and re.fullmatch(r'-?(?:0|[1-9]\d*)?(?:\.\d*)?(?:[eE][+-]?\d*)?',token): raise _Incomplete
                raise TransportError('Некорректное JSON-число.')
            return
        for literal in ('true','false','null'):
            if ch == literal[0]:
                tail = text[i:i+len(literal)]
                if not literal.startswith(tail): raise TransportError('Повреждено JSON-значение.')
                if len(tail) < len(literal): raise _Incomplete
                i += len(literal); return
        raise TransportError('Недопустимое начало JSON-значения.')
    try:
        value(node=schema); whitespace()
        if i != n: raise TransportError('Повтор объекта или лишний текст после JSON.')
        return True
    except _Incomplete:
        return False


def strict_loads(text):
    if not isinstance(text,str):raise ValueError('Ответ JSON должен быть текстом.')
    # Same supported nesting bound as streaming prefix validation, before recursion.
    depth=0;quoted=False;escaped=False
    for char in text:
        if quoted:
            if escaped:escaped=False
            elif char=='\\':escaped=True
            elif char=='"':quoted=False
        elif char=='"':quoted=True
        elif char in '[{':
            depth+=1
            if depth>100:raise ValueError('Слишком глубокая вложенность JSON.')
        elif char in ']}':depth-=1
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result: raise ValueError('Повтор JSON-ключа: '+key)
            result[key] = value
        return result
    def constant(value): raise ValueError('Недопустимое JSON-число: '+value)
    def finite(value):
        number=float(value)
        if not math.isfinite(number):raise ValueError('JSON-число вне конечного диапазона.')
        return number
    result=json.loads(text,object_pairs_hook=pairs,parse_constant=constant,parse_float=finite)
    # JSON escape syntax permits lone surrogates; UTF-8 storage/hashing does not.
    # Reject them at decoding rather than failing after a checkpoint or ID lookup.
    pending=[result]
    while pending:
        value=pending.pop()
        if isinstance(value,str):
            if any(0xD800<=ord(char)<=0xDFFF for char in value):raise ValueError('Непарный Unicode surrogate в JSON-строке.')
        elif isinstance(value,dict):pending.extend(value);pending.extend(value.values())
        elif isinstance(value,list):pending.extend(value)
    return result


ASSEMBLY_VERSION = 1


def digest(text):return hashlib.sha256(text.encode()).hexdigest()


def overlaps(left,right):
    # Bounded exact candidates; a larger repeated block requires explicit recovery.
    return [n for n in range(1,min(len(left),len(right),4096)+1) if left.endswith(right[:n])]


def join_fragments(parts, manifest=None, *, schema=None, terminal=False):
    """Raw offsets are Python characters; accepted offsets are recorded separately.

    Always prefer valid literal concatenation. Only a uniquely schema-compatible
    overlap may be removed. No missing fields/references are checked on prefixes.
    """
    result='';raw_offset=0;boundaries=[]
    for index,part in enumerate(parts):
        text=part['text']
        if digest(text)!=part['sha256']:raise TransportError('Нарушена целостность сохранённого фрагмента.')
        if part['offset']!=raw_offset:raise TransportError('Пропущен или переставлен фрагмент JSON.')
        raw_offset+=len(text);literal=result+text;remove=0;failures=[]
        if result and prefix_complete(result):raise TransportError('Повтор объекта или лишний фрагмент после полного JSON.')
        try:prefix_complete(literal)
        except TransportError as invalid:
            duplicate='Повтор JSON-ключа' in str(invalid)
            if duplicate and not (terminal and index==len(parts)-1):raise
            candidates=[]
            for count in ([] if duplicate else overlaps(result,text)):
                try:
                    prefix_complete(result+text[count:],schema)
                    candidates.append(count)
                except TransportError as exc:failures.append(dict(overlap=count,reason=str(exc)))
            if len(candidates)==1:remove=candidates[0]
            elif candidates:
                raise TransportError('Неоднозначная граница фрагментов: '+str(candidates)+'. Требуется повтор только последнего продолжения.')
            elif not terminal or index!=len(parts)-1:
                raise TransportError(str(invalid)) from invalid
            # Terminal syntax errors are returned intact to the existing repair.
        boundaries.append(dict(index=index,raw_offset=part['offset'],assembled_offset=len(result),
            removed_prefix=remove,source_sha256=part['sha256'],prefix_sha256=digest(result),rejected=failures))
        result+=text[remove:]
    built=dict(version=ASSEMBLY_VERSION,offset_unit='python_characters',boundaries=boundaries,
        raw_length=raw_offset,assembled_length=len(result),sha256=digest(result))
    if manifest is not None:
        if manifest and manifest!=built:raise TransportError('Нарушена целостность манифеста сборки.')
        manifest.update(built)
    return result


def stage_output_plan(slot, messages, config):
    stage='repair' if slot.startswith('creative_correction_') else 'creative' if slot.startswith(('creative_', 'editor_proposal')) else 'world' if slot=='world' else 'review' if slot.startswith(('completeness','quality_review')) else 'quality' if slot.startswith('quality') else 'repair'
    if slot in ('draft_field','draft_character'):
        return dict(requested_output=config['max_tokens'],visible_target=None,reasoning_allowance=None,output_limit=config['max_tokens'])
    # Output size follows candidate/scope size, bounded by the user's ceiling.
    size=estimate(messages)
    target=config['max_tokens'] if stage=='world' else max(1024,int(size*({'review':0.30,'repair':0.75,'quality':0.90,'creative':0.90}[stage])))
    if stage=='world' and config.get('budget_mode')=='auto':
        from backend.services.token_budget import world_output
        target = world_output(config, messages)
    if stage=='review':target=min(8192,max(2048,int(size*0.30)))
    if config.get('_world_budget_policy') in (2, 3) and stage != 'world':
        from backend.services.token_budget import structured_output
        visible = min(target, max(4096,size//2)) if stage=='creative' else target
        target = structured_output(config,visible)
    override=config.get('_draft_stage_output_limits',{}).get(stage)
    ratio=config.get('_world_reasoning_ratio')
    visible=target//(1+ratio) if ratio else None
    return dict(requested_output=target,visible_target=visible,
                reasoning_allowance=target-visible if visible is not None else None,
                output_limit=min(config['max_tokens'],target if override is None else override))


def stage_output_limit(slot, messages, config):
    return stage_output_plan(slot,messages,config)['output_limit']


def response_slots(journal, slot):
    redirects = journal.get('response_retries', {})
    path = [slot]
    seen = {slot}
    while slot in redirects:
        slot = redirects[slot]
        if slot in seen:
            raise TransportError('Повреждена история повторных проверок.')
        path.append(slot)
        seen.add(slot)
    return path


def response(repo,jid,journal,slot,messages,config,context,generate,cancel):
    # A confirmed retry gets a new response slot. Historical parts are immutable.
    logical_slot=slot
    slots=response_slots(journal,slot)
    slot=slots[-1]
    saved=journal.get('responses',{}).get(slot,{})
    if logical_slot.startswith('creative_') and not saved.get('complete') and saved.get('parts'):
        first=saved['parts'][0].get('request_id')
        if first and hasattr(repo,'preparation_request_messages'):
            original=repo.preparation_request_messages(jid,first)
            if original:messages=original
    capabilities = config.get('_model_capabilities', {})
    context = min(context, capabilities.get('context_window',context))
    stage_plan = stage_output_plan(logical_slot,messages,config)
    output_limit = min(stage_plan['output_limit'],capabilities.get('max_output_tokens',config['max_tokens']))

    # An epoch may change the per-request limits; it never grants a new total.
    budget = journal.setdefault('token_budget', config.get('_draft_token_budget',
        3*MAX_FRAGMENTS*(context+config['max_tokens'])))
    budget = min(budget, config.get('_draft_token_budget', budget))

    def envelope(request):
        bound = estimate(request) + 512
        reservation = bound
        limit = min(output_limit, context-bound)
        if '_budget_caps' in config:
            from backend.services.token_budget import plan_request
            structured = config['provider']=='deepseek' and not any(m['role']=='assistant' for m in request)
            plan = plan_request(config,logical_slot,request,output_limit,temperature=config['temperature'],
                                response_format={'type':'json_object'} if structured else None)
            limit = min(limit,plan['output_allowance'])
            reservation = max(bound,plan['estimated_input']+plan['safety_margin'])
            if config.get('budget_mode') == 'auto':
                reservation = max(reservation,plan['reservation_input'])
                remaining = budget-journal.get('actual_tokens',0)-journal.get('reserved_tokens',0)-reservation
                if remaining < 256:
                    raise TransportError('Исчерпан бюджет токенов генерации. Ответ сохранён.')
                limit = min(limit,remaining)
                cap = config.get('_draft_cost_budget_usd')
                if cap is not None:
                    from backend.services.usage import price_snapshot
                    from datetime import datetime, timezone
                    price = price_snapshot(config, datetime.now(timezone.utc))
                    if price is None: raise TransportError('Тариф неизвестен: нельзя гарантировать бюджет расходов.')
                    if price['version'] != 'local':
                        funds = Decimal(str(cap))-Decimal(journal.get('actual_cost','0'))-Decimal(journal.get('reserved_cost','0'))
                        affordable = int((funds*1000000-reservation*Decimal(price['input']))/Decimal(price['output']))
                        if affordable < 256: raise TransportError('Исчерпан бюджет расходов. Ответ сохранён.')
                        limit = min(limit,affordable)
        return reservation, limit
    record = journal.setdefault('responses',{}).setdefault(slot,{'parts':[],'complete':False})
    if not record['complete'] and not record.get('failure'):record['output_limit']=output_limit
    schema=None
    if logical_slot=='world':
        # Resume may assemble a historical provider response containing contacts.
        # Acceptance is broader than the contract for new generation.
        from backend.services.draft_schema import world_state_schema
        schema=world_state_schema()
    def assemble():
        manifest=record.setdefault('assembly',{})
        try:
            result=join_fragments(record['parts'],manifest,schema=schema,terminal=record['complete'])
        except TransportError as exc:
            record['assembly_error']=str(exc)
            repo.save_response_journal(jid,journal)
            raise
        record.pop('assembly_error',None)
        try:record['document_state']='empty' if record['complete'] and record['parts'] and not result else 'complete' if prefix_complete(result) else 'incomplete'
        except TransportError:record['document_state']='syntax_error'
        repo.save_response_journal(jid,journal)
        return result
    text=assemble()
    # Legacy journals may have several empty parts from repeated Resume clicks.
    # Keep all bytes/accounting, but never spend another request on that slot.
    if record.get('parts') and not record['parts'][-1]['text'].strip():
        record.setdefault('failure',empty_diagnostic(record['parts'][-1]))
    if record.get('failure'):
        # A changed output policy may recover a known LENGTH, never an unknown
        # transport outcome or an identical empty request. Keep the failed slot
        # intact and retain any visible JSON prefix in the new response slot.
        last=record['parts'][-1] if record.get('parts') else {}
        request=deepcopy(messages)
        if text:request += [{'role':'assistant','content':text},{'role':'user','content':CONTINUE}]
        from llm import thinking_options
        _, limit = envelope(request)
        effective=dict(provider=config.get('provider'),model=config.get('model'),
            thinking=thinking_options(config.get('provider'),config.get('model'),config.get('thinking','off'))[0],
            max_tokens=limit)
        previous=last.get('effective_config',{})
        changed=bool(previous) and any(previous.get(k)!=v for k,v in effective.items())
        # Historical fingerprints included temperature even when Thinking made
        # the SDK omit it. Do not let an ignored temperature change reopen an
        # earlier failed policy after A -> B -> A.
        known_policy=any(
            prior.get('failure') and prior.get('parts')
            and prior.get('assembly',{}).get('sha256')==record.get('assembly',{}).get('sha256')
            and all(prior['parts'][-1].get('effective_config',{}).get(k)==v for k,v in effective.items())
            for prior in (journal['responses'][key] for key in slots))
        fingerprint=digest(json.dumps([request,effective,config.get('temperature')],ensure_ascii=False,sort_keys=True))
        if (record['failure'].get('code') in ('reasoning_budget_exhausted','empty_output_limit')
                and last.get('finish_reason')=='length' and changed and not known_policy and limit>=256
                and not journal.get('pending') and not cancel.is_set()
                and fingerprint not in journal.get('empty_requests',{})):
            new_slot=logical_slot+'_policy_'+fingerprint
            if new_slot in journal['responses']:
                raise TransportError('Повтор этой политики уже сохранён; автоматический повтор запрещён.')
            journal['responses'][new_slot]=dict(parts=deepcopy(record['parts'][:-1]),complete=False,retry_of=slot)
            journal.setdefault('response_retries',{})[slot]=new_slot
            repo.save_response_journal(jid,journal)
            return response(repo,jid,journal,logical_slot,messages,config,context,generate,cancel)
        repo.save_response_journal(jid,journal)
        raise TransportError(record['failure']['message'])
    single_request=logical_slot in ('draft_field','draft_character') or logical_slot.startswith(('completeness_advisory_', 'editor_proposal'))
    if single_request and record['parts']:return text
    if record['complete'] and record['document_state']!='incomplete':return text
    if record['complete']:
        record['complete']=False
        repo.save_response_journal(jid,journal)
    if journal.get('pending'): raise TransportError('Исход прошлого запроса неизвестен; повтор запрещён.')
    def accounting():
        if not hasattr(repo,'request_log'):return {}
        rows=repo.request_log(job_id=jid)
        return rows[0] if rows else {}
    while not cancel.is_set():
        if text and prefix_complete(text):
            record['complete']=True
            repo.save_response_journal(jid,journal)
            return text
        if len(record['parts']) >= MAX_FRAGMENTS: raise TransportError('Исчерпан лимит пяти фрагментов. Ответ сохранён.')
        request = deepcopy(messages)
        if text:
            request += [{'role':'assistant','content':text},{'role':'user','content':CONTINUE}]
            repo.draft_phase(jid,'reviewing' if slot.startswith(('completeness','quality_review')) else 'developing' if slot.startswith('creative_') else 'continuing')
        input_bound, limit = envelope(request)
        if limit < 256: raise TransportError(f'Контекст {context} не вмещает полный запрос: требуется минимум {input_bound+256} токенов. Текст сохранён, запрос не отправлен.')
        from llm import thinking_options
        record['effective_config'] = dict(provider=config.get('provider'),model=config.get('model'),
            thinking=thinking_options(config.get('provider','local'),config['model'],config.get('thinking','off'))[0],
            context_length=context,max_tokens=limit)
        if config.get('_world_budget_policy'):
            record['budget_plan']=dict(stage_plan,policy_version=config['_world_budget_policy'],output_allowance=limit)
        journal['active_response']=slot
        fingerprint=digest(json.dumps([request,{k:v for k,v in record['effective_config'].items() if k!='context_length'},config.get('temperature')],ensure_ascii=False,sort_keys=True))
        rejection=next((failure.get('diagnostic') for failure in reversed(journal.get('http_failures',[]))
            if failure.get('request_fingerprint')==fingerprint and failure.get('status')==400
            and failure.get('diagnostic',{}).get('reason') in HTTP_REASONS
            and failure['diagnostic']['reason']!='unclassified_rejection'),None)
        if rejection:
            record['http_failure']=rejection
            repo.save_response_journal(jid,journal)
            raise TransportError(rejection['message']+' Исправь параметры или сборку запроса перед продолжением.',rejection)
        prior=journal.get('empty_requests',{}).get(fingerprint)
        grant=journal.get('empty_retries',{}).get(fingerprint,{})
        authorized=grant.get('slot')==slot and grant.get('epoch')==journal.get('recovery_epoch',0) and not grant.get('used')
        if prior and not authorized:
            record['failure']=dict(prior['failure'])
            repo.save_response_journal(jid,journal)
            raise TransportError(record['failure']['message'])
        # A conservative reserved token envelope bounds even calls with missing
        # provider usage. Accounting remains actual usage in llm_requests.
        reserved = journal.get('reserved_tokens',0)
        if reserved+journal.get('actual_tokens',0)+input_bound+limit > budget: raise TransportError('Исчерпан бюджет токенов генерации. Ответ сохранён.')
        previous_cost=journal.get('reserved_cost','0')
        cap = config.get('_draft_cost_budget_usd')
        if cap is not None:
            from backend.services.usage import price_snapshot
            from datetime import datetime, timezone
            pricing = price_snapshot(config,datetime.now(timezone.utc))
            if pricing is None: raise TransportError('Тариф неизвестен: нельзя гарантировать бюджет расходов.')
            upper = Decimal(0) if pricing['version']=='local' else (input_bound*Decimal(pricing['input'])+limit*Decimal(pricing['output']))/1000000
            cost = Decimal(journal.get('reserved_cost','0'))+upper
            if cost+Decimal(journal.get('actual_cost','0')) > Decimal(str(cap)): raise TransportError('Исчерпан бюджет расходов. Ответ сохранён.')
            journal['reserved_cost'] = str(cost)
        journal['reserved_tokens'] = reserved+input_bound+limit
        if authorized:grant['used']=True
        journal['pending'] = {'slot':slot,'offset':sum(len(p['text']) for p in record['parts']),'text':''}
        repo.save_response_journal(jid,journal)  # commit BEFORE opening a paid request
        def settle(metadata, rejected=False):
            inp,out=metadata.get('input_tokens'),metadata.get('output_tokens')
            known=type(inp) is int and type(out) is int
            if known or rejected:
                journal['reserved_tokens']=reserved
                if known:journal['actual_tokens']=journal.get('actual_tokens',0)+inp+out
            amount=metadata.get('cost_usd')
            if amount is not None or rejected:
                journal['reserved_cost']=previous_cost
                if amount is not None:journal['actual_cost']=str(Decimal(journal.get('actual_cost','0'))+Decimal(amount))
        fragment = ''; ended = False
        try:
            try:
                for chunk in generate(request,limit):
                    fragment += chunk
                    journal['pending']['text'] = fragment
                    repo.save_response_journal(jid,journal)
                    repo.preparation_progress(jid,text+fragment)
                    if cancel.is_set(): return None
                ended = True
            except OutputLimitReached:
                ended = False
            if cancel.is_set(): return None
        except ProviderHTTPError as exc:
            # A rejected HTTP request before streaming has a known outcome.
            metadata=accounting()
            settle(metadata,rejected=not bool(fragment))
            journal['pending']=None
            diagnostic=public_diagnostic(dict(code='provider_http_rejection',http_status=exc.status_code,
                reason=exc.diagnostic.get('reason'),request_id=metadata.get('id'),received_text=bool(fragment)))
            record['http_failure']=diagnostic
            journal.setdefault('http_failures',[]).append(dict(slot=slot,status=exc.status_code,
                reservation_released=not bool(fragment),request_fingerprint=fingerprint,diagnostic=diagnostic,provider_error=exc.diagnostic))
            retries=record.get('http_retries',0)
            record['http_retries']=retries+1
            repo.save_response_journal(jid,journal)
            if not single_request and exc.status_code in (429,503) and not fragment and retries<2:
                if cancel.wait(min(2**retries,4)):return None
                continue
            raise TransportError(diagnostic['message'],diagnostic) from None
        except MemoryError:
            raise
        except Exception:
            # Network errors and cancellation have unknown billing/output, even
            # if no visible characters arrived. Do not turn them into a retry.
            raise TransportError('Запрос прерван; его исход неизвестен. Полученный текст сохранён, слепой повтор запрещён.') from None
        record.pop('http_failure',None)
        metadata=accounting()
        settle(metadata)
        part = dict(provider=config.get('provider'),model=re.sub(r'[^A-Za-z0-9_./:-]','',str(config.get('model','')))[:128],request_id=metadata.get('id'),usage=json.loads(metadata['usage_json']) if metadata.get('usage_json') else None,provider_finish_reason=metadata.get('finish_reason'),text=fragment,sha256=hashlib.sha256(fragment.encode()).hexdigest(),offset=sum(len(p['text']) for p in record['parts']),requested_output_limit=limit,finish_reason='stop' if ended else 'length')
        part.update(effective_config=deepcopy(record['effective_config']),request_fingerprint=fingerprint)
        if 'budget_plan' in record:part['budget_plan']=dict(record['budget_plan'])
        # Verify the prior manifest before extending it; retain every raw part.
        record.pop('assembly',None)
        record['parts'].append(part)
        record['complete'] = ended
        journal['pending'] = None
        repo.save_response_journal(jid,journal)
        repo.preparation_progress(jid,text+fragment)
        text=assemble()
        repo.preparation_progress(jid,text)
        if not fragment.strip():
            record['failure']=empty_diagnostic(part)
            journal.setdefault('empty_requests',{})[fingerprint]=dict(slot=slot,request_id=part['request_id'],failure=record['failure'])
            repo.save_response_journal(jid,journal)
            raise TransportError(record['failure']['message'])
        if single_request or record['document_state']!='incomplete' or (ended and not text):
            record['complete']=True
            repo.save_response_journal(jid,journal)
            return text
        record['complete']=False
        repo.save_response_journal(jid,journal)
        if not fragment:raise TransportError('Пустое продолжение: ответ сохранён, автоматический повтор остановлен.')
    return None
