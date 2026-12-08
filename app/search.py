import threading

from app.domain.contracts import DEMOS
from app.domain.engine import evaluate
from app.errors import BusinessError, Missing
from app.jsoncodec import dump, object_value
from app.policies import get
from app.releases import active, checked_snapshot

# Long handover paragraphs (up to the engine's character bound) are accepted;
# the previous 16 KiB guard rejected realistic multi-paragraph descriptions.
QUERY_MAX_BYTES = 131_072
MAX_EXAMPLES = 1000

# A release's materialized snapshot is immutable once published (new versions
# get new generation rows).  The first read of a generation still verifies its
# checksum through checked_snapshot(); subsequent queries against the same
# version reuse the parsed rows so a 200-question batch does not re-parse and
# re-hash 4,000 pages per question.  Direct callers of releases.checked_snapshot
# (including the storage-divergence test) always perform the full check.
_SNAPSHOT_CACHE: dict[tuple[int, str], list] = {}
_SNAPSHOT_CACHE_LOCK = threading.Lock()
_SNAPSHOT_CACHE_MAX = 8


def verified_snapshot(db, current):
    key = (current["generation"], current["checksum"])
    cached = _SNAPSHOT_CACHE.get(key)
    if cached is not None:
        return cached
    rows = checked_snapshot(db, current)
    with _SNAPSHOT_CACHE_LOCK:
        _SNAPSHOT_CACHE[key] = rows
        if len(_SNAPSHOT_CACHE) > _SNAPSHOT_CACHE_MAX:
            for old_key in list(_SNAPSHOT_CACHE)[:-_SNAPSHOT_CACHE_MAX]:
                _SNAPSHOT_CACHE.pop(old_key, None)
    return rows


def context_for(actor, current, query):
    context = {"actor": actor.name, "role": actor.role,
               "revision": current["revision"], "generation": current["generation"]}
    if "minute" in query:
        context["minute"] = query["minute"]
    if current.get("index_key"):
        context["index_key"] = current["index_key"]
    return context


def execute(query, rows, policy, context):
    query = object_value(query, "query")
    if sum(len(str(key)) for key in query) > 1500 or len(dump(query).encode("utf-8")) > QUERY_MAX_BYTES:
        raise BusinessError("Query exceeds its size limit")
    try:
        result = object_value(evaluate(query, rows, policy, context), "result")
        items = result.get("items")
        if not isinstance(items, list) or any(not isinstance(item, dict) or
             not isinstance(item.get("id"), str) or not item["id"] for item in items):
            raise BusinessError("Invalid item list returned by search")
        dump(result)
    except (ValueError, TypeError, KeyError, OverflowError) as error:
        raise BusinessError(str(error)[:300]) from error
    return result


def live_search(db, query, actor):
    query = object_value(query, "query")
    current = active(db)
    if current is None:
        raise Missing("Publish a catalog before searching")
    rows = verified_snapshot(db, current)
    policy = get(db, current["revision"])
    context = context_for(actor, current, query)
    # Bind the in-process retrieval index to this exact released snapshot so
    # repeated queries against one version share the precomputed structures.
    context["index_key"] = f"release:{current['generation']}:{current['checksum']}"
    result = execute(query, [body for _, _, body in rows], policy, context)
    return {**result, "generation": current["generation"], "revision": current["revision"],
            "snapshot": current["checksum"]}


def validate_examples(rows, policy, actor, examples=None, current=None):
    current = current or {"revision": 0, "generation": 0}
    cases = examples if examples is not None else DEMOS
    if not isinstance(cases, (list, tuple)) or not 1 <= len(cases) <= MAX_EXAMPLES:
        raise BusinessError(f"Supply 1–{MAX_EXAMPLES} query examples")
    output = []
    for case in cases:
        if not isinstance(case, (list, tuple)) or len(case) != 2:
            raise BusinessError("Each example is [query, expected_top_id]")
        query, expected = case
        query = object_value(query, "example query")
        if expected is not None and not isinstance(expected, str):
            raise BusinessError("Expected item ID must be a string or null")
        result = execute(query, rows, policy, context_for(actor, current, query))
        actual = result["items"][0]["id"] if result["items"] else None
        output.append({"expected": expected, "actual": actual, "pass": actual == expected})
    return {"matched": sum(row["pass"] for row in output), "total": len(output), "cases": output}
