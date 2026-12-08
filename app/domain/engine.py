from hashlib import sha256
import json

from .index import QUERY_TEXT_MAX, get_index
from .text import normalize, terms

FOLLOWUPS = ("该页", "这一步", "上面", "那里", "该处", "这一项")


def bounded(value, label, maximum):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(f"{label}长度须为 1–{maximum} 字")
    return value.strip()


def principal(context):
    return bounded(context.get("actor", "demo-viewer"), "操作人", 100)


def _authorized(manual, actor, branch):
    return manual.get("kind") == "manual" and not manual.get("withdrawn") and (
        manual["branch"] == branch and actor in manual["operators"]
    )


def visible_manuals(records, actor, branch):
    return {row["id"]: row for row in records if _authorized(row, actor, branch)}


def manual_snapshot(visible, context):
    documents = [visible[key] for key in sorted(visible)]
    material = json.dumps(documents, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return [context.get("revision", 0), sha256(material.encode()).hexdigest()]


def _citation(manual, score, matched):
    return {
        "id": manual["id"], "title": manual["title"], "section": manual["section"],
        "page": manual["page"], "edition": manual["edition"],
        "text": manual["text"], "score": score, "matched_terms": sorted(matched),
    }


def _reply(reason, items=None):
    return {"items": items or [], "abstention": reason}


def _followup(query, records, visible, branch, actor, context):
    cursor = query.get("previous_turn")
    if cursor is None:
        return None, None
    cursor = bounded(cursor, "对话承接标识", 100)
    reference = next((row for row in records if row["id"] == cursor and row.get("kind") == "turn"), None)
    if not reference or reference["actor"] != actor or reference["branch"] != branch:
        return None, "unavailable_previous_turn"
    if reference["snapshot"] != manual_snapshot(visible, context) or reference["manual"] not in visible:
        return None, "stale_previous_turn"
    return reference, None


def evaluate(query, records, policy, context):
    branch = bounded(query.get("branch"), "直营网点", 50)
    text = normalize(bounded(query.get("text"), "问题", QUERY_TEXT_MAX))
    actor = principal(context)
    cutoff = policy.get("cutoff")
    if type(cutoff) is not int or not 1 <= cutoff <= 20 or type(policy.get("enabled")) is not bool:
        raise ValueError("手册检索策略配置无效")
    if not policy["enabled"]:
        return _reply("retrieval_disabled")
    if branch not in policy["principals"].get(actor, ()):
        return _reply("access_or_evidence_unavailable")
    visible = visible_manuals(records, actor, branch)
    previous, invalid = _followup(query, records, visible, branch, actor, context)
    if invalid:
        return _reply(invalid)
    opening = query.get("previous_turn") is not None and any(marker in text for marker in FOLLOWUPS)
    query_terms = terms(text)
    index = get_index(records, context.get("index_key"))
    # Device numbers inside a long handover paragraph are the decisive key.
    # The bonus is uncapped and identifier-specific; shared fault boilerplate
    # can no longer tie a group of same-template pages and win by page order.
    code_bonus = index.code_bonus(text)
    ranked = []
    for row in visible.values():
        rid = row["id"]
        raw_tags = row.get("tags") or []
        norm_tags = index.norm_tags.get(rid)
        if isinstance(raw_tags, list) and norm_tags is not None and len(norm_tags) == len(raw_tags):
            tag_matches = {tag for tag, normalized_tag in zip(raw_tags, norm_tags)
                           if isinstance(tag, str) and normalized_tag is not None
                           and normalized_tag in text}
        else:
            tag_matches = {tag for tag in raw_tags
                           if isinstance(tag, str) and normalize(tag) in text}
        doc_terms = index.lex_terms.get(rid)
        if doc_terms is None:
            doc_terms = terms((row.get("section") or "") + " " + (row.get("text") or ""))
        evidence = query_terms.intersection(doc_terms)
        score = 3 * len(tag_matches) + min(len(evidence), 6) + code_bonus.get(rid, 0)
        if opening and previous and previous["manual"] == rid:
            score += max(cutoff, 4)
        if score >= cutoff:
            ranked.append((-score, rid, row, score, tag_matches))
    if not ranked:
        return _reply("access_or_evidence_unavailable")
    # Only the top three citations are materialized; ordering is score desc,
    # then record id asc (the deterministic page-order tie break).
    top = sorted(ranked, key=lambda item: (item[0], item[1]))[:3]
    ordered = [_citation(row, score, matched) for _, _, row, score, matched in top]
    return _reply(None, ordered)
