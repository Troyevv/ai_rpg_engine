"""Provider-authored public activity, short discovery batches and selected-character expansion."""

import json
from collections import Counter
from copy import deepcopy

from pydantic import ValidationError

from backend.runtime_v3.calendar import age_on, current_time, date_parts, exact_age, profile_of
from backend.runtime_v3.life import capabilities
from backend.runtime_v3.models import assert_world_state_v3_invariants, identity
from backend.runtime_v3.reproduction import known_birth
from backend.runtime_v3.smartphone import candidate, domain, external_posts, publish, read_domain, shelf
from backend.runtime_v3.smartphone_models import AppCommand, Batch, Candidate, PublicAction, SearchResult
from backend.services.world import CARD_FIELDS


def messages(instruction, payload):
    return [
        dict(role="system", content=instruction),
        dict(role="user", content=json.dumps(payload, ensure_ascii=False)),
    ]


def setting(snapshot):
    campaign = snapshot.get("campaign", {}).get("campaign", {})
    return dict(
        world={
            key: str(campaign[key])[:800]
            for key in ("title", "genre", "era", "setting", "public_description")
            if campaign.get(key)
        },
        calendar=current_time(snapshot["world_state"]),
    )


def social_names(snapshot):
    cards = {c["id"]: c["name"] for c in snapshot.get("character_cards", [])}
    from backend.runtime_v3.kinship import visible_name
    state = snapshot["world_state"]
    return {
        cid: visible_name(state,cid,state["camera"]["controlled_actor_id"],cards.get(cid) or cid)
        for cid, actor in snapshot["world_state"]["characters"].items()
    }


NETWORK_VOICE = """Это экран смартфона. Каждый NPC здесь обычный пользователь: покажи только то, что он набрал и отправил. Художественная сцена уже происходит в Narrative. В поле text не веди повествование, не описывай жесты, настроение со стороны или скрытый смысл реплики.
Обычный пост — бытовая мысль по конкретному поводу. Часто человеку хватает пары слов: он жмёт «отправить» и ничего не поясняет. Разворачивай текст, если самому автору есть что рассказать, например подробности объявления или отзыв. Комментарий цепляется за конкретные слова собеседника; ответ может быть шуткой, возражением, уточнением или одной реакцией.
Примеры манеры письма (ситуация → отправленный текст):
• Флористка показывает поставку → «Сегодня привезли шикарные пионы 😍 Кому букет на выходные — пишите!»
• Нужна рекомендация от местных → «Кто-нибудь знает нормальную пиццерию в центре?»
• Человек опоздал на работу → «Ну всё, я официально ненавижу понедельники 😂»
• Вернулся с дороги → «Наконец-то дома»
• Друг опять предложил идти пешком через весь город → «Тимур, ты серьёзно? 🤣»
• В ветке про маршрут друг отвечает на подкол → «да там две остановки всего»
Антипримеры. «Пионы раскрывались, будто утро училось дышать» превращает объявление в литературную метафору. «В конце концов, дорога домой — это всегда путь к себе» навязывает философский итог. «Она замерла у двери, вслушиваясь в тишину квартиры» звучит как абзац рассказчика. «Возвращаюсь в знакомые стены, снимаю пальто и позволяю этому вечеру начаться» превращает простое «я дома» в выверенную сцену. Пропусти такие обороты, мораль и психологический разбор.
Примеры показывают регистр, а не события мира. Не копируй и не перефразируй их для ленты. Возьми другой повод из жизни именно этого автора. Даже если прежние посты написаны литературно, учитывай их тему и связи, не подражай их прозе. Выбирай сленг, мемы, юмор, сокращения, эмодзи и пунктуацию по привычкам, возрасту, отношениям и культуре персонажа. Для одного эмодзи привычны, другой обойдётся без них. Не переноси в сеттинг чужие технологии, имена и реалии.
"""


def network_profile(snapshot, cid, audience):
    from backend.runtime_v3.personality import CARD_FIELDS as labels, visible_item

    state = snapshot["world_state"]
    actor = state["characters"][cid]
    card = next((c for c in snapshot.get("character_cards", []) if c["id"] == cid), {"fields": {}})
    fields = card["fields"]
    profile = actor.get("personality")
    voice = {}
    for field in ("communication", "preferences", "habits", "traits", "temperament"):
        if profile is None:
            value = fields.get(labels[field], "")
        else:
            value = " ".join(
                item["text"] for item in profile["items"].values()
                if item["field"] == field and all(visible_item(state, cid, item, observer) for observer in audience)
            )
        if value:
            voice[field] = value[:180]
    from backend.runtime_v3.space_time import experienced_age
    age = experienced_age(state, actor)
    return dict(
        age=age if age is not None else exact_age(card),
        voice=voice,
        role=fields.get("Роль", "")[:160],
        interests=[fields[k][:160] for k in ("Интересы", "Увлечения") if fields.get(k)],
        public_bio=read_domain(state)["profiles"].get(cid, "")[:220],
    )


def social_prompt(snapshot, source=None, *, refresh=False, events=()):
    state = snapshot["world_state"]
    data = read_domain(state)
    owner = state["camera"]["controlled_actor_id"]
    from backend.runtime_v3.birth_identity import is_game_birth

    audience = state["characters"]
    authors = [
        cid for cid in audience
        if cid != owner and capabilities(state, cid)["can_act"]
        and (not is_game_birth(state, cid) or all(known_birth(state, cid, observer) for observer in audience))
    ]
    if not authors:
        return None, []
    offset = (data["sequence"] + state["meta"]["world_time"] // 120) % len(authors)
    authors = (authors[offset:] + authors[:offset])[:3]
    external = external_posts(data)
    feed = (row for row in data["publications"].values() if (row["post_id"] or row["id"]) not in external)
    recent = sorted(feed, key=lambda r: r["sequence"], reverse=True)[:6]
    # Preserve the conversation a reply belongs to even when its root is an
    # older post, a news article or a published Q&A outside the home feed.
    reply_context = set()
    if source:
        message = data["publications"][source]
        reply_context = {rid for rid in (source, message["reply_to"], message["post_id"]) if rid}
        shown = {r["id"] for r in recent}
        recent.extend(data["publications"][rid] for rid in sorted(reply_context - shown))
    from backend.services.phone_catalog import public_context, public_facts

    community = public_context(snapshot, [])
    common = public_facts(state, authors, require_known=True)
    # Only shared, witnessed physical events belong in this multi-author public context.
    witnessed = [
        dict(text=e["text"][:400], minute=e.get("minute"), turn=e.get("turn_id"))
        for e in events
        if isinstance(e, dict)
        and isinstance(e.get("text"), str)
        and e.get("medium") in ("action", "observation")
        and e.get("interaction_channel") not in ("phone", "call")
        and isinstance(e.get("witnesses"), list)
        and all(cid in e["witnesses"] for cid in authors)
        and isinstance(e.get("fact_ids"), list) and e["fact_ids"]
        and all(isinstance(fid, str) and fid in common for fid in e.get("fact_ids", []))
    ][-2:]
    names = social_names(snapshot)
    schema = Batch[PublicAction].model_json_schema()
    schema["$defs"]["PublicAction"]["properties"]["author"]["enum"] = authors
    cast = []
    interlocutors = {*authors, owner}
    for cid in authors:
        cast.append(
            dict(
                id=cid,
                name=names[cid],
                **network_profile(snapshot, cid, authors),
                work=[role for role in community["public_roles"] if role["actor_id"] == cid][:2],
                relationships=[
                    dict(target=r["target_id"], dimensions=r["dimensions"])
                    for r in state["relationships"].values()
                    if r["source_id"] == cid and r["target_id"] in interlocutors
                ][:8],
            )
        )
    return messages(
        "Public social activity/2. Ты ведёшь живую публичную соцсеть мира. Пиши по-русски. "
        + NETWORK_VOICE
        + " У каждого автора есть жизнь за пределами сцены: смена или учёба, увлечения, игры, книги, "
        "музыка и местная культура. Дай людям самим начать разговор, кинуть мем, позвать соседей, "
        "попросить рекомендацию, пошутить или поспорить под чужим постом. Придумывай бытовые поводы "
        "в рамках известного мира. Лента не обязана обсуждать героя или пересказывать Narrative. "
        "Новости, афиша и недавнее событие — возможные поводы, история постов помогает продолжить "
        "публичный разговор и избежать повторов. Личные особенности и отношения направляют только "
        "соответствующего автора. Комментарии и ответы адресуй конкретной реплике. "
        "Пост не подтверждает истинность текста. Не разглашай чужие сведения, не играй за героя. "
        "Для каждого действия скопируй в author точный id из authors. Имена, номера, адресаты отношений "
        "и авторы прежних постов не являются допустимыми идентификаторами, если их нет в этом списке. "
        "У поста target=null. Для комментария, лайка или репоста выбери конкретную запись по автору и теме. "
        "Если она в public_posts, скопируй её id в target. Если создаёшь её в этом же ответе, дай ей "
        "уникальный тематический ref, например new:concert, и скопируй это имя в target реакции. "
        "Пример связей: пост о концерте ref=new:concert, пост о походе ref=new:hike, вопрос о билетах "
        "target=new:concert ref=new:tickets, ответ на вопрос target=new:tickets. "
        "Порядок соседних постов ничего не обозначает. Имя можно дать только посту или комментарию. "
        "Лайк адресуется конкретному тексту, репост — только исходному посту. "
        "Возвращай JSON по схеме. Для like/repost текст не нужен."
        + (
            " Игрок обновил ленту. Напиши 2–4 новых самостоятельных поста. Дай авторам разные голоса и темы: "
            "личные наблюдения, свои интересы, события и повседневные дела. Персонажи могут откликаться друг "
            "на друга. Учитывай предыдущие записи, не повторяй их. Герой не обязан быть темой. "
            "Время остаётся прежним."
            if refresh
            else " Ответь на source по существу. Для реакции на это сообщение скопируй source в target. Остальная ветка в public_posts даёт контекст."
            if source
            else " Фоновая активность. NPC сами выбирают повод для поста или разговора между собой."
        ),
        dict(
            world=community["world"],
            calendar=community["calendar"],
            technology=community["technology"],
            community={
                "places": community["places"][:6],
                "organizations": community["organizations"][:4],
                "observances": community["upcoming_observances"][:3],
                "news": [{k: row[k] for k in ("id", "title", "summary")} for row in community["news"][:3]],
                "events": community["events"][:3],
            },
            authors=cast,
            shared_knowledge=list(common.values())[-6:],
            recent_events=witnessed,
            source=source,
            public_posts=[{**r, "text": r["text"][:700 if r["id"] in reply_context else 320]} for r in recent],
            schema=schema,
        ),
    ), authors


def social_result(snapshot, raw, prompt, seed, *, refresh=False, archived_ordinals=False):
    payload = json.loads(prompt[1]["content"]) if prompt else {}
    authors = {a["id"] for a in payload.get("authors", [])}
    state = snapshot["world_state"]
    names = social_names(snapshot)
    by_name = {}
    for cid, name in names.items():
        by_name.setdefault(name.casefold(), []).append(cid)
    existing = domain(state)["publications"]
    offered = existing.keys() if archived_ordinals else {p["id"] for p in payload.get("public_posts", [])}
    is_reply = {rid: bool(existing[rid]["post_id"]) for rid in offered if rid in existing}
    actions = Batch[object].model_validate_json(raw).actions
    # A repeated label has no unique referent, even if one declaration later fails validation.
    labels = Counter(row["ref"] for row in actions if isinstance(row, dict) and isinstance(row.get("ref"), str))
    ambiguous = {label for label, count in labels.items() if count > 1 or label in offered}
    references = {}
    prior_posts = (
        {(p["author"], p["text"]) for p in existing.values() if not p["post_id"]} if refresh else set()
    )
    plan = []
    warnings = []
    new_posts = set()
    for i, record in enumerate(actions):
        try:
            action = PublicAction.model_validate(record)
            author = action.author
            if author not in names:
                matches = by_name.get(author.casefold(), [])
                if len(matches) == 1:
                    author = matches[0]
            if (
                author not in state["characters"]
                or author not in authors
                or author == state["camera"]["controlled_actor_id"]
                or not capabilities(state, author)["can_act"]
            ):
                raise ValueError("Автор не входит в список доступных NPC.")
            target = action.target
            if archived_ordinals:
                if "ref" in action.model_fields_set:
                    raise ValueError("Неверный формат действия.")
                if target and target.startswith("@"):
                    target = references.get(target)
            else:
                if action.ref and action.kind not in ("post", "comment"):
                    raise ValueError("Имя ссылки может принадлежать только посту или комментарию.")
                if target in ambiguous:
                    raise ValueError("Имя цели неоднозначно.")
                if target in references:
                    target = references[target]
                elif target is not None and target not in offered:
                    raise ValueError("Цель не совпадает с показанной публикацией или уникальной предыдущей записью.")
            if action.kind != "post" and target not in is_reply:
                raise ValueError("Исходная публикация отсутствует.")
            if action.kind == "repost" and is_reply[target]:
                raise ValueError("Репост доступен для исходной публикации.")
            if action.kind in ("post", "comment") and not action.text:
                raise ValueError("Провайдер не вернул текст публикации.")
            if action.kind == "post":
                if action.target:
                    raise ValueError("Новый пост не может ссылаться на другую запись.")
                key = (author, action.text)
                if refresh and (key in new_posts or key in prior_posts):
                    raise ValueError("Провайдер повторил публикацию.")
                new_posts.add(key)
        except ValueError as exc:
            reason = "Неверный формат действия." if isinstance(exc, ValidationError) else str(exc)
            warnings.append(dict(section="social_activity", index=i, action="drop_record", reason=reason))
            continue

        rid = identity("social", seed, i)
        if action.kind in ("post", "comment"):
            is_reply[rid] = action.kind == "comment"
            if action.ref and action.ref not in ambiguous:
                references[action.ref] = rid
            if archived_ordinals:
                # Keep the original slot, but a reaction never creates a publication to reply to.
                references[f"@{i + 1}"] = rid
        plan.append((author, action, rid, target))

    if (refresh and not new_posts) or (warnings and not plan):
        reason = warnings[0]["reason"] if warnings else ""
        raise ValueError(("Провайдер не вернул новых публикаций. " + reason).strip())
    for author, action, rid, target in plan:
        publish(state, author, action.kind, rid, text=action.text, target=target)
    return warnings


def search_result(snapshot, cmd, raw):
    state = snapshot["world_state"]
    actor = cmd.actor_id
    book = shelf(state, actor)
    rows = SearchResult.model_validate_json(raw).candidates
    filters = cmd.filters
    names = set()
    results = []
    for i, brief in enumerate(rows):
        if not filters.min_age <= brief.age <= filters.max_age or filters.gender not in ("any", brief.gender):
            raise ValueError("Возраст или пол в выдаче расходится с фильтрами.")
        if filters.location.strip() and filters.location.strip().casefold() != brief.location.casefold():
            raise ValueError("Место в анкете расходится с фильтром.")
        if brief.name.casefold() in names:
            raise ValueError("Повтор имени внутри выдачи.")
        names.add(brief.name.casefold())
        cid = identity("candidate", actor, cmd.operation_id, i)
        book["candidates"][cid] = Candidate(
            **brief.model_dump(), id=cid, search_date=current_time(state)["date"]
        ).model_dump()
        results.append(cid)
    book.update(filters=filters.model_dump(), results=results, searched=True)
    book["candidates"] = {
        cid: c for cid, c in book["candidates"].items() if cid in results or c["character_id"]
    }


def expand(snapshot, cmd, raw, jid):
    from backend.services.npc_review import card_fields

    state = snapshot["world_state"]
    item = candidate(state, cmd.actor_id, cmd.target)
    obj = json.loads(raw)
    if not isinstance(obj, dict) or obj.get("name") != item["name"]:
        raise ValueError("Имя карточки расходится с выбранной анкетой.")
    fields = card_fields(obj.get("fields"), complete=True)
    birth = obj.get("birth_date")
    date_parts(birth, profile_of(state))
    if item["search_date"] and age_on(birth, item["search_date"], profile_of(state)) != item["age"]:
        raise ValueError("Дата рождения не соответствует возрасту на дату поиска.")
    age = age_on(birth, current_time(state)["date"], profile_of(state))
    fields["Возраст"] = str(age if age is not None else item["age"])
    for key, brief in [("Роль", "occupation"), ("Внешность", "appearance"), ("Характер", "personality")]:
        if not fields[key].startswith(item[brief]):
            # Keep the public description if the expansion replaced its identity anchor.
            fields[key] = item[brief]
    cid = identity("dating_npc", cmd.actor_id, item["id"])
    add_character(snapshot, cid, item["name"], fields, dict(
        birth_date=birth, biological_sex=item["gender"], life_status="alive", developmental_stage="adult"))
    domain(state)["profiles"][cid] = item["bio"]
    item.update(character_id=cid, job_id=jid)


def add_character(snapshot, cid, name, fields, attributes):
    from backend.runtime_v3.npc_identity import initial_character
    from backend.runtime_v3.personality import initialize_profiles
    from backend.services.npc_review import assign_new_portrait
    state = snapshot["world_state"]
    if cid in state["characters"]:
        raise ValueError("Идентификатор NPC уже занят.")
    state["characters"][cid] = initial_character(cid, name, attributes)
    card = dict(id=cid, name=name, fields=fields, aliases=[], is_player=False)
    snapshot["character_cards"].append(card)
    initialize_profiles(dict(world_state=state, character_cards=[card]))
    assign_new_portrait(state, cid)


def execute(repo, job, handle, stream, config):
    from backend.repositories.smartphone import finish_job
    from backend.services.usage import tracked_stream
    from context_builder import describe_context

    cmd = AppCommand.model_validate(config["smartphone"])
    snap = json.loads(job["before_json"])
    state = snap["world_state"] = assert_world_state_v3_invariants(snap["world_state"])
    authors = []
    from backend.services import phone_catalog as catalog
    if cmd.action == "generate":
        from backend.runtime_v3.repository import read_history
        with repo.connect() as db:
            history, _ = read_history(db, snap.get("history_head"))
        prompt, ctx = catalog.catalog_prompt(snap, cmd.app, history["events"])
    elif cmd.action == "apply":
        prompt = catalog.employer_prompt(snap,cmd)
    elif cmd.action == "ask":
        qid = identity("question", cmd.operation_id)
        prompt = catalog.question_prompt(snap,cmd.target,domain(state)["questions"][qid])
    elif cmd.action == "search":
        prompt = messages(
            "Dating search/1. Напиши по-русски около пяти разных кратких анкет взрослых. "
            "Строго соблюдай возраст, пол и точное название места. Учитывай мягкие пожелания и сеттинг. "
            "Без скрытых биографий. JSON по схеме.",
            dict(**setting(snap), filters=cmd.filters.model_dump(), schema=SearchResult.model_json_schema()),
        )
    elif cmd.action == "accept":
        brief = candidate(state, cmd.actor_id, cmd.target)
        prompt = messages(
            "Dating character/1. Разверни выбранную анкету в полноценного NPC на русском языке. "
            "Сохрани все показанные сведения. Верни JSON {name,birth_date,fields}. Дата YYYY-MM-DD "
            "соответствует возрасту на дату поиска. Заполни все поля, начни роль, внешность и характер "
            "точными фразами анкеты, затем развивай их. Не начинай встречу или роман.",
            dict(
                **setting(snap), candidate=brief, card_fields=CARD_FIELDS, calendar_profile=profile_of(state)
            ),
        )
    elif cmd.action == "refresh":
        from backend.runtime_v3.repository import read_history

        with repo.connect() as db:
            history, _ = read_history(db, snap.get("history_head"))
        prompt, authors = social_prompt(snap, refresh=True, events=history["events"])
        if not authors:
            raise ValueError("В этом мире пока некому опубликовать запись.")
    else:
        prompt, authors = social_prompt(snap, identity("publication", cmd.actor_id, cmd.operation_id))

    def connected(connection):
        handle.stream = connection
        if handle.cancelled.is_set():
            connection.close()

    cached = config.get("_smartphone_result")
    if prompt and cached is None:
        from context_builder import estimate
        output = min(4200,config["update_tokens"])
        limit = min(config["context_length"]-output,config.get("_budget_caps",{}).get("max_input") or config["context_length"])
        if estimate(prompt)>limit:
            raise ValueError("Контекст приложения не помещается в выбранное окно модели.")
    raw = (
        cached
        if cached is not None
        else "".join(
            tracked_stream(
                repo,
                stream,
                job["id"],
                "smartphone_" + cmd.action,
                config,
                prompt,
                describe_context(prompt),
                max_tokens=min(4200, config["update_tokens"]),
                temperature=config.get("temperature", 0.8),
                model=config["model"],
                provider=config.get("provider", "local"),
                api_key=handle.api_key,
                cancel_event=handle.cancelled,
                on_stream=connected,
                require_complete=True,
                response_format={"type": "json_object"},
            )
        )
        if prompt
        else '{"actions":[]}'
    )
    if handle.cancelled.is_set():
        return

    def apply(after, history=None):
        if cmd.action == "generate":
            catalog.apply_catalog(after,cmd.app,raw,ctx,cmd.operation_id)
        elif cmd.action == "apply":
            batch = catalog.deliver_application(after,cmd,raw)
            if history is not None:
                history.update(batch)
        elif cmd.action == "ask":
            if prompt:
                catalog.apply_question(after,cmd.target,qid,raw,cmd.operation_id)
        elif cmd.action == "search":
            search_result(after, cmd, raw)
        elif cmd.action == "accept":
            expand(after, cmd, raw, job["id"])
        else:
            return social_result(after, raw, prompt, cmd.operation_id, refresh=cmd.action == "refresh",
                                 archived_ordinals=cached is not None and config.get("_social_contract", 1) == 1)

    # Journal a validated provider response before the canonical SQLite transaction.
    # A failed projection can then retry without buying or changing the same result.
    if cached is None:
        apply(deepcopy(snap))
        journal = {"_smartphone_result": raw}
        if cmd.action in ("refresh", "post", "comment"):
            journal["_social_contract"] = 2
        with repo.connect() as db:
            written = db.execute(
                """UPDATE game_jobs SET config_json=json_patch(config_json,?)
                WHERE id=? AND attempt_epoch=? AND status IN ('generating','extracting')""",
                (json.dumps(journal, ensure_ascii=False), job["id"], job["attempt_epoch"]),
            ).rowcount
            if not written:
                return
    continuation = finish_job(repo, job, cmd, apply)
    if continuation and not handle.cancelled.is_set():
        from backend.services.communication import execute as communicate
        next_job = repo.get_job(job["id"])
        communicate(repo,next_job,handle,stream,dict(config,communication=continuation))


def consider(before, snapshot, history, config, generate, cancelled, warnings):
    """Use game time and the existing optional simulation budget, once per interval."""
    from backend.runtime_v3.simulation import optional_generate, BackgroundGenerationError

    state = snapshot["world_state"]
    if (
        state["meta"]["communication"].get("presentation") != "phone"
        or not state["meta"]["communication"].get("social")
        or cancelled.is_set()
    ):
        return
    data = domain(state)
    now = state["meta"]["world_time"]
    last = data["last_considered"]
    if last is None:
        last = before["world_state"]["meta"]["world_time"]
        data["last_considered"] = last
    if now - last < 180 and (now - last < 45 or not history.get("events")):
        return
    data["last_considered"] = now
    from backend.services.phone_catalog import background_activity
    from backend.runtime_v3.phone_listings import merge_history
    index = data["activity_index"]
    data["activity_index"] += 1
    prompt, apply = background_activity(snapshot,history,index,identity("background_social",now,state["meta"]["turn_id"]))
    if not prompt:
        return
    try:
        raw = "".join(
            optional_generate(generate)(
                "social_activity",
                prompt,
                min(1800 + (config.get("_reasoning_reserve", 0) if config.get("_lta_interval") else 0), config["update_tokens"]),
                0.7,
                response_format={"type": "json_object"},
            )
        )
        staged = dict(snapshot,world_state=deepcopy(state))
        batch = {}
        skipped = apply(staged,raw,batch) or []
    except (ValueError, BackgroundGenerationError) as exc:
        warnings.append(dict(section="social_activity", reason=str(exc), action="discard_background"))
        return
    if not cancelled.is_set():
        warnings.extend(skipped)
        merge_history(history,batch)
        snapshot["world_state"] = staged["world_state"]
        history["state_changes"].append(
            dict(kind="social_activity", minute=now, sequence=domain(staged["world_state"])["sequence"])
        )
