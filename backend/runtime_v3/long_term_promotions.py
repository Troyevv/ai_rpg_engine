"""Bounded identity preparation for accepted long-term event proposals.

The normal resolver still owns creation. An active participant in a dated
episode can become a recurring NPC without a separate job or relationship.
"""

from backend.runtime_v3.models import identity
from backend.runtime_v3.resolver import normalized


def prepare(raw, snapshot, candidate_ids, *, full_cards=False, episode=False):
    promotions = raw.records["promotions"]
    if len(promotions) > 2:
        raise ValueError("Не более двух новых личностей на группу исходов.")
    remap = {}
    allowed = set()
    names = {}
    for card in snapshot["character_cards"]:
        actor = snapshot["world_state"]["characters"].get(card["id"], {})
        aliases = [actor.get("display_name") or ""]
        aliases.extend(row["display_name"] for row in actor.get("public_identities", {}).values())
        for rename in actor.get("name_history", []):
            aliases.extend([rename["previous"], rename["current"]])
        for name in [card["name"], *card.get("aliases", []), *aliases]:
            if name.strip():
                names.setdefault(normalized(name).casefold(), set()).add(card["id"])
    retained = []
    for row in promotions:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("name"), str)
            or not isinstance(row.get("id"), str)
        ):
            raise ValueError("Повреждена предлагаемая личность.")
        cid = row["id"]
        name = normalized(row["name"]).casefold()
        if not name:
            raise ValueError("Не указана личность нового персонажа.")
        existing = names.get(name, set())
        if cid in snapshot["world_state"]["characters"] and cid not in existing:
            raise ValueError(
                "Promotion не может заменить существующий canonical ID новой личностью или переименовать его."
            )
        if len(existing) > 1:
            raise ValueError("Неоднозначная существующая личность.")
        if existing:
            if cid not in existing:
                raise ValueError(
                    "Возможный дубликат: используй существующий canonical ID, не объединяй личности по имени."
                )
            remap[cid] = cid
            continue
        continuity = any(
            cid in (r.get("actor_id"), r.get("source_id"), r.get("target_id"))
            for section in (
                "role_changes",
                "residence_changes",
                "social_relation_changes",
            )
            for r in raw.records[section]
            if isinstance(r, dict)
        )
        source = next(
            (
                e
                for e in raw.records["events"]
                if isinstance(e, dict)
                and cid in e.get("participants", [])
                and (e.get("evidence") or full_cards and e.get("text"))
            ),
            None,
        )
        creation = (row.get('character', {}).get('nature') or {}).get('creator_id')
        if not source or not (episode or continuity or creation in snapshot['world_state']['characters']):
            raise ValueError("Новый персонаж не нужен принятой роли или связи.")
        stable = identity("character", sorted(candidate_ids), name)
        if stable in snapshot["world_state"]["characters"]:
            remap[cid] = stable
            continue
        remap[cid] = stable
        allowed.add(stable)
        # LTA 01 keeps the initial structured card. Later changes use the
        # usual evidence-bound deltas. Archived variants retain minimal cards.
        if full_cards:
            from backend.services.npc_review import card_fields
            row["fields"] = card_fields(row.get("fields", {}))
        else:
            row["fields"] = {}
        retained.append(row)
        names[name] = {stable}
    raw.records["promotions"] = retained

    raw.records = remap_references(raw.records, remap)
    raw.final_scene = remap_references(raw.final_scene, remap)
    return allowed


def remap_references(value, remap, field=None):
    if isinstance(value, str):
        if (field is None or field in ('id', 'participants', 'witnesses', 'perceived_by', 'characters',
                                       'actors', 'actor', 'target', 'co_residents', 'agreed_by', 'scheduled_for')
                or field.endswith(('_id', '_ids'))):
            return remap.get(value, value)
        return value
    if isinstance(value, list):
        return [remap_references(v, remap, field) for v in value]
    if isinstance(value, dict):
        return {k: remap_references(v, remap, k) for k, v in value.items()}
    return value
