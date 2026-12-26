import json
import logging
import re
from collections.abc import Callable, Iterator
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from app.db import get_conn
from app.guardrails import get_guardrail_pipeline
from app.llm import get_llm_client
from app.mcp_client import DiscoveredMCPTool, get_mcp_manager
from app.registries import tool_registry
from app.security_policies import AgentPolicyEngine, TurnTrace
from app.schemas import (
    ChatMessageCreate,
    ChatThreadCreate,
    ChatThreadUpdate,
    ListItemInput,
    NoteIngestRequest,
    PantryItemCreate,
    TaskChecklistItem,
    TaskCreate,
    TaskUpdate,
)
from app.services.entities import list_core_entities, lookup_entity
from app.services.household import (
    get_household_ai_instructions_prompt,
    normalize_circle,
    shared_circles_for_sql,
)
from app.services.ingest import ingest_file_from_path, ingest_note, refine_document
from app.services.kitchen import (
    adapt_recipe,
    add_list_items,
    find_or_create_list_by_name,
    list_items_for_list,
    list_pantry_items,
    upsert_pantry_item,
)
from app.services.search import get_document_by_id, hybrid_search, query_events
from app.services.connectors import call_registered_connector_tool, get_all_connector_tools_for_user
from app.services.mcp_actions import create_pending_action
from app.services.tasks import create_task, list_tasks, update_task

logger = logging.getLogger(__name__)


def _apply_output_guardrails(
    answer: str,
    assistant_meta: dict[str, Any] | None = None,
) -> str:
    """Sanitize/flag assistant answers when GUARDRAILS_ENABLED=true (O(1) no-op otherwise)."""
    res = get_guardrail_pipeline().guard_output(answer)
    if res.flagged and assistant_meta is not None:
        assistant_meta["security_flags"] = res.to_metadata()
    return res.text


def _merge_tuning(
    thread_tuning: dict[str, Any] | None,
    message_tuning: dict[str, Any] | None,
) -> dict[str, Any]:
    merged: dict[str, Any] = dict(thread_tuning or {})
    if message_tuning:
        for key, value in message_tuning.items():
            if value is not None and value != [] and value != "":
                merged[key] = value
    return merged


_NO_RECORD_RE = re.compile(
    r"\b(no record|no records|not found|couldn't find|could not find|no mention|do not have|don't have)\b",
    re.IGNORECASE,
)


def _date_variants(raw_date: str | None) -> list[str]:
    if not raw_date:
        return []
    iso = str(raw_date)[:10]
    variants = [iso]
    try:
        dt = date.fromisoformat(iso)
        variants.append(dt.strftime("%B %d, %Y").replace(" 0", " ").lower())
        variants.append(dt.strftime("%b %d, %Y").replace(" 0", " ").lower())
        variants.append(dt.strftime("%B %Y").lower())
    except ValueError:
        pass
    return variants


def select_relevant_sources(
    collected: dict[str, dict[str, Any]],
    answer: str,
    max_sources: int = 5,
) -> list[dict[str, Any]]:
    """Keep only sources actually referenced in the answer or explicitly opened via get_document."""
    if not collected:
        return []

    ans_low = (answer or "").lower()
    if _NO_RECORD_RE.search(ans_low) and len(ans_low) < 280:
        # Don't show unrelated distractor source cards when no matching record exists
        opened = [
            {k: v for k, v in s.items() if not k.startswith("_")}
            for s in collected.values()
            if s.get("_opened")
        ]
        return opened[:2]

    scored: list[tuple[float, dict[str, Any]]] = []
    for src in collected.values():
        score = float(src.get("_score", 0.0))
        cited = False
        if src.get("_opened"):
            score += 10.0
            cited = True

        title = (src.get("title") or "").strip()
        if title:
            t_low = title.lower()
            if t_low in ans_low:
                score += 10.0
                cited = True
            else:
                tokens = [w for w in re.findall(r"[a-z0-9]{4,}", t_low) if w not in ("note", "document", "visit", "check", "2024", "2025", "2026")]
                if tokens and sum(1 for tok in tokens if tok in ans_low) >= max(2, len(tokens) // 2 + 1):
                    score += 6.0
                    cited = True

        for d_str in _date_variants(src.get("event_date") or src.get("doc_date")):
            if d_str and d_str in ans_low:
                score += 6.0
                cited = True
                break

        scored.append((score, {**src, "_cited": cited}))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    cited_items = [s for _, s in scored if s.get("_cited")]
    chosen = cited_items[:max_sources] if cited_items else [s for _, s in scored[:2]]
    return [{k: v for k, v in s.items() if not k.startswith("_")} for s in chosen]


def _parse_tool_date(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        if len(cleaned) == 10:
            d = date.fromisoformat(cleaned)
            return datetime(d.year, d.month, d.day, 12, 0, 0, tzinfo=timezone.utc)
        dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _format_history_for_llm(prior_messages: list[dict[str, Any]]) -> list[dict[str, str]]:
    history: list[dict[str, str]] = []
    for m in prior_messages[-10:]:
        role = m.get("role")
        if role not in ("user", "assistant"):
            continue
        content = (m.get("content") or "").strip()
        if role == "assistant":
            meta = m.get("metadata") or {}
            captures = meta.get("captures") or []
            if captures:
                cap_notes = [
                    f"document_id={c.get('document_id')}, title={json.dumps(c.get('title') or 'Untitled')}, status={c.get('status', 'processed')}"
                    for c in captures
                    if isinstance(c, dict) and c.get("document_id") and not c.get("deleted")
                ]
                if cap_notes:
                    suffix = "\n[Saved record(s) in this turn: " + "; ".join(cap_notes) + "]"
                    content = f"{content}{suffix}" if content else suffix.strip()
        if content:
            history.append({"role": role, "content": content})
    return history


def _hydrate_thread_captures(
    messages: list[dict[str, Any]],
    *,
    viewer_user: str | None = None,
    viewer_circles: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Refresh persisted capture cards, task cards & MCP action cards inside chat_messages.metadata with live DB state."""
    doc_ids: list[str] = []
    seen_docs: set[str] = set()
    task_ids: list[str] = []
    seen_tasks: set[str] = set()
    action_ids: list[str] = []
    seen_actions: set[str] = set()
    for msg in messages:
        meta = msg.get("metadata")
        if not isinstance(meta, dict):
            continue
        for cap in meta.get("captures") or []:
            if isinstance(cap, dict) and cap.get("document_id"):
                did = str(cap["document_id"])
                if did not in seen_docs:
                    seen_docs.add(did)
                    doc_ids.append(did)
        for t in meta.get("tasks") or []:
            if isinstance(t, dict) and t.get("id"):
                tid = str(t["id"])
                if tid not in seen_tasks:
                    seen_tasks.add(tid)
                    task_ids.append(tid)
        for act in meta.get("pending_actions") or []:
            if isinstance(act, dict) and act.get("id"):
                aid = str(act["id"])
                if aid not in seen_actions:
                    seen_actions.add(aid)
                    action_ids.append(aid)

    if not doc_ids and not task_ids and not action_ids:
        return messages

    allowed_circles = shared_circles_for_sql(viewer_circles)
    docs_by_id: dict[str, dict[str, Any]] = {}
    events_by_doc: dict[str, list[dict[str, Any]]] = {}
    tasks_by_id: dict[str, dict[str, Any]] = {}
    actions_by_id: dict[str, dict[str, Any]] = {}
    hidden_doc_ids: set[str] = set()
    hidden_task_ids: set[str] = set()

    with get_conn() as conn:
        if doc_ids:
            doc_rows = conn.execute(
                """
                SELECT id, title, summary, category, people, entities, tags, s3_key,
                       status, error_message, progress_stage, progress_detail,
                       visibility, COALESCE(domain, 'household') AS domain,
                       owner_user, external_source, external_id, external_url
                FROM documents
                WHERE id = ANY(%s::uuid[])
                  AND (
                      visibility = ANY(%s::text[])
                      OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, ingested_by, '')) = lower(%s))
                  )
                """,
                (doc_ids, allowed_circles, viewer_user, viewer_user),
            ).fetchall()
            docs_by_id = {str(r["id"]): dict(r) for r in doc_rows}
            visible_doc_ids = list(docs_by_id.keys())
            if len(visible_doc_ids) < len(doc_ids):
                missing_doc_ids = [d for d in doc_ids if d not in docs_by_id]
                existing_hidden = conn.execute(
                    "SELECT id FROM documents WHERE id = ANY(%s::uuid[])",
                    (missing_doc_ids,),
                ).fetchall()
                hidden_doc_ids = {str(r["id"]) for r in existing_hidden}
            if visible_doc_ids:
                event_rows = conn.execute(
                    """
                    SELECT id, document_id, event_date, date_precision, people, entities,
                           category, title, provider_or_location, details
                    FROM events
                    WHERE document_id = ANY(%s::uuid[])
                    ORDER BY event_date DESC, created_at DESC
                    """,
                    (visible_doc_ids,),
                ).fetchall()
                for ev in event_rows:
                    ev_dict = dict(ev)
                    ev_dict["id"] = str(ev_dict["id"])
                    ev_dict["document_id"] = str(ev_dict["document_id"]) if ev_dict.get("document_id") else None
                    ev_dict["event_date"] = str(ev_dict["event_date"])
                    events_by_doc.setdefault(str(ev["document_id"]), []).append(ev_dict)

        if task_ids:
            task_rows = conn.execute(
                """
                SELECT id, title, notes, checklist, status, priority,
                       due_at, remind_at, snoozed_until, recurrence,
                       assignee, visibility, owner_user, entities,
                       source_document_id, source_thread_id, completed_at, updated_at
                FROM tasks
                WHERE id = ANY(%s::uuid[])
                  AND (
                      visibility = ANY(%s::text[])
                      OR (%s::text IS NOT NULL AND lower(owner_user) = lower(%s))
                  )
                """,
                (task_ids, allowed_circles, viewer_user, viewer_user),
            ).fetchall()
            for r in task_rows:
                td = dict(r)
                td["id"] = str(td["id"])
                for k in ("due_at", "remind_at", "snoozed_until", "completed_at", "updated_at"):
                    if td.get(k) is not None:
                        td[k] = td[k].isoformat()
                for k in ("source_document_id", "source_thread_id"):
                    if td.get(k) is not None:
                        td[k] = str(td[k])
                tasks_by_id[td["id"]] = td
            if len(tasks_by_id) < len(task_ids):
                missing_task_ids = [t for t in task_ids if t not in tasks_by_id]
                existing_hidden_t = conn.execute(
                    "SELECT id FROM tasks WHERE id = ANY(%s::uuid[])",
                    (missing_task_ids,),
                ).fetchall()
                hidden_task_ids = {str(r["id"]) for r in existing_hidden_t}

        if action_ids and viewer_user:
            action_rows = conn.execute(
                """
                SELECT id, thread_id, owner_user, server_name, server_label,
                       tool_name, namespaced_tool, summary, arguments, status,
                       result_payload, error_message, expires_at, decided_at,
                       created_at, updated_at
                FROM mcp_pending_actions
                WHERE id = ANY(%s::uuid[])
                  AND lower(owner_user) = lower(%s)
                """,
                (action_ids, viewer_user),
            ).fetchall()
            for r in action_rows:
                ad = dict(r)
                for k in ("id", "thread_id"):
                    if ad.get(k) is not None:
                        ad[k] = str(ad[k])
                for k in ("expires_at", "decided_at", "created_at", "updated_at"):
                    if ad.get(k) is not None:
                        ad[k] = ad[k].isoformat()
                actions_by_id[ad["id"]] = ad

    hydrated: list[dict[str, Any]] = []
    for msg in messages:
        meta = msg.get("metadata")
        if not isinstance(meta, dict) or (
            not meta.get("captures") and not meta.get("tasks") and not meta.get("pending_actions")
        ):
            hydrated.append(msg)
            continue
        new_meta = dict(meta)
        if meta.get("captures"):
            new_captures: list[dict[str, Any]] = []
            for cap in meta.get("captures") or []:
                if not isinstance(cap, dict) or not cap.get("document_id"):
                    continue
                did = str(cap["document_id"])
                if did in hidden_doc_ids:
                    # Never leak restricted/private document metadata on a shared thread
                    continue
                live = docs_by_id.get(did)
                if not live:
                    cap_vis = (cap.get("visibility") or "household").lower()
                    cap_owner = (cap.get("owner_user") or "").lower()
                    if cap_vis not in allowed_circles and (
                        not viewer_user or cap_owner != viewer_user.lower()
                    ):
                        continue
                    new_captures.append({**cap, "deleted": True})
                else:
                    new_captures.append(
                        {
                            **cap,
                            "deleted": False,
                            "status": live["status"],
                            "error_message": live["error_message"],
                            "progress_stage": live.get("progress_stage"),
                            "progress_detail": live.get("progress_detail") or {},
                            "visibility": live.get("visibility") or "household",
                            "domain": live.get("domain") or "household",
                            "owner_user": live.get("owner_user"),
                            "external_source": live.get("external_source"),
                            "external_id": live.get("external_id"),
                            "external_url": live.get("external_url"),
                            "title": live["title"],
                            "summary": live["summary"],
                            "category": live["category"],
                            "people": live["people"] or [],
                            "entities": live["entities"] or [],
                            "tags": live["tags"] or [],
                            "s3_key": live["s3_key"],
                            "events": events_by_doc.get(did, []),
                            "events_created": len(events_by_doc.get(did, [])),
                        }
                    )
            new_meta["captures"] = new_captures
        if meta.get("tasks"):
            new_tasks: list[dict[str, Any]] = []
            for t in meta.get("tasks") or []:
                if not isinstance(t, dict) or not t.get("id"):
                    continue
                tid = str(t["id"])
                if tid in hidden_task_ids:
                    continue
                live_t = tasks_by_id.get(tid)
                if not live_t:
                    t_vis = (t.get("visibility") or "household").lower()
                    t_owner = (t.get("owner_user") or "").lower()
                    if t_vis not in allowed_circles and (
                        not viewer_user or t_owner != viewer_user.lower()
                    ):
                        continue
                    new_tasks.append({**t, "deleted": True})
                else:
                    new_tasks.append({**t, **live_t, "deleted": False})
            new_meta["tasks"] = new_tasks
        if meta.get("pending_actions"):
            new_actions: list[dict[str, Any]] = []
            for act in meta.get("pending_actions") or []:
                if not isinstance(act, dict) or not act.get("id"):
                    continue
                aid = str(act["id"])
                live_a = actions_by_id.get(aid)
                # Pending actions are strictly private to their owner
                if live_a:
                    new_actions.append({**act, **live_a})
            new_meta["pending_actions"] = new_actions
        hydrated.append({**msg, "metadata": new_meta})
    return hydrated


def _build_tool_executor(
    question: str,
    collected_sources: dict[str, dict[str, Any]],
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    thread_id: UUID | str | None = None,
    default_visibility: str = "household",
    collected_captures: list[dict[str, Any]] | None = None,
    collected_tasks: list[dict[str, Any]] | None = None,
    collected_quick_replies: list[str] | None = None,
    collected_pending_actions: list[dict[str, Any]] | None = None,
    collected_meal_plans: list[dict[str, Any]] | None = None,
    mcp_tool_map: dict[str, DiscoveredMCPTool] | None = None,
    allow_capture: bool = False,
    policy_engine: AgentPolicyEngine | None = None,
) -> Callable[[str, dict[str, Any]], Any]:
    engine = policy_engine or AgentPolicyEngine(
        TurnTrace(
            user=current_user,
            thread_id=str(thread_id) if thread_id else None,
            default_visibility=default_visibility,
        )
    )

    def _record_source(doc_key: str, entry: dict[str, Any]) -> None:
        prev = collected_sources.get(doc_key)
        if not prev:
            collected_sources[doc_key] = entry
            return
        merged = {**prev, **{k: v for k, v in entry.items() if v is not None}}
        merged["_opened"] = bool(prev.get("_opened") or entry.get("_opened"))
        merged["_score"] = max(float(prev.get("_score", 0.0)), float(entry.get("_score", 0.0)))
        collected_sources[doc_key] = merged

    def _run_tool(name: str, args: dict[str, Any]) -> Any:
        if name == "query_events":
            results = query_events(
                query=args.get("query", question),
                person=args.get("person"),
                category=args.get("category"),
                date_from=args.get("date_from"),
                date_to=args.get("date_to"),
                limit=int(args.get("limit", 8)),
                current_user=current_user,
                user_circles=user_circles,
                domain="household",
            )
            for item in results:
                if item.get("document_id"):
                    doc_key = str(item["document_id"])
                    s3_key = item.get("s3_key")
                    sim = float(item["similarity"]) if item.get("similarity") is not None else 0.5
                    _record_source(
                        doc_key,
                        {
                            "document_id": doc_key,
                            "title": item.get("document_title") or item.get("title"),
                            "event_date": str(item["event_date"]),
                            "s3_key": s3_key,
                            "file_url": f"/api/documents/{doc_key}/file" if s3_key else None,
                            "_score": sim * 3.0,
                        },
                    )
            engine.record_result(name, args, results)
            return results

        if name == "hybrid_search":
            results = hybrid_search(
                query=args.get("query", question),
                person=args.get("person"),
                date_from=args.get("date_from"),
                date_to=args.get("date_to"),
                limit=int(args.get("limit", 8)),
                current_user=current_user,
                user_circles=user_circles,
                domain="household",
            )
            for item in results:
                doc_key = str(item["document_id"])
                s3_key = item.get("s3_key")
                sim = float(item["cosine_similarity"]) if item.get("cosine_similarity") is not None else 0.5
                kw_bonus = 1.5 if item.get("keyword_match") else 0.0
                _record_source(
                    doc_key,
                    {
                        "document_id": doc_key,
                        "title": item.get("title"),
                        "doc_date": str(item["doc_date"]) if item.get("doc_date") else None,
                        "s3_key": s3_key,
                        "file_url": f"/api/documents/{doc_key}/file" if s3_key else None,
                        "_score": sim * 3.0 + kw_bonus,
                    },
                )
            engine.record_result(name, args, results)
            return results

        if name == "get_document":
            doc = get_document_by_id(args["document_id"], current_user=current_user, user_circles=user_circles)
            if doc:
                doc_key = str(doc["id"])
                s3_key = doc.get("s3_key")
                _record_source(
                    doc_key,
                    {
                        "document_id": doc_key,
                        "title": doc.get("title"),
                        "doc_date": str(doc["doc_date"]) if doc.get("doc_date") else None,
                        "s3_key": s3_key,
                        "file_url": f"/api/documents/{doc_key}/file" if s3_key else None,
                        "download_url": doc.get("download_url"),
                        "_opened": True,
                        "_score": 5.0,
                    },
                )
            result = doc or {"error": "Document not found"}
            engine.record_result(name, args, result)
            return result

        if name == "lookup_entity":
            result = lookup_entity(
                query=args.get("query", ""),
                entity_type=args.get("entity_type"),
                limit=int(args.get("limit", 10)),
            )
            engine.record_result(name, args, result)
            return result

        if allow_capture and name == "save_note":
            text = (args.get("text") or "").strip()
            if not text:
                return {"error": "Note text cannot be empty"}
            decision = engine.evaluate_before(name, args, default_visibility=default_visibility)
            if not decision.allowed:
                return decision.to_error_payload()
            meta: dict[str, Any] = {"captured_via": "chat"}
            if args.get("related_document_id"):
                meta["related_document_id"] = str(args["related_document_id"])
            raw_vis = (args.get("visibility") or default_visibility or "household").strip().lower()
            vis = normalize_circle(raw_vis, "household")
            req = NoteIngestRequest(
                text=text,
                title=(args.get("title") or "").strip() or None,
                doc_date=_parse_tool_date(args.get("doc_date")),
                ingested_by=current_user,
                owner_user=current_user,
                visibility=vis,
                category=(args.get("category") or "").strip() or None,
                entities=[str(e).strip() for e in (args.get("entities") or []) if str(e).strip()],
                metadata=meta,
            )
            res = ingest_note(req)
            res_dict = res.model_dump(mode="json")
            if collected_captures is not None:
                collected_captures.append(res_dict)
            return {
                "saved": True,
                "deduplicated": res.deduplicated,
                "document_id": str(res.document_id),
                "visibility": res.visibility,
                "title": res.title,
                "summary": res.summary,
                "category": res.category,
                "entities": res.entities,
                "events_created": res.events_created,
                "derived_entities": [d.get("canonical_name") for d in res.derived_entities],
            }

        if allow_capture and name == "update_note":
            doc_id = (args.get("document_id") or "").strip()
            updated_text = (args.get("updated_text") or "").strip()
            if not doc_id or not updated_text:
                return {"error": "Both document_id and updated_text are required"}
            decision = engine.evaluate_before(name, args, default_visibility=default_visibility)
            if not decision.allowed:
                return decision.to_error_payload()
            res = refine_document(
                doc_id,
                updated_text=updated_text,
                title=(args.get("title") or "").strip() or None,
                doc_date=_parse_tool_date(args.get("doc_date")),
                category=(args.get("category") or "").strip() or None,
                entities=[str(e).strip() for e in (args.get("entities") or []) if str(e).strip()] or None,
                current_user=current_user,
                user_circles=user_circles,
            )
            if not res:
                return {"error": f"Document {doc_id} not found"}
            res_dict = res.model_dump(mode="json")
            if collected_captures is not None:
                collected_captures.append(res_dict)
            return {
                "updated": True,
                "document_id": str(res.document_id),
                "title": res.title,
                "summary": res.summary,
                "category": res.category,
                "entities": res.entities,
                "events_created": res.events_created,
                "derived_entities": [d.get("canonical_name") for d in res.derived_entities],
            }

        if allow_capture and name == "offer_quick_replies":
            raw_opts = args.get("options") or []
            cleaned: list[str] = []
            seen_opts: set[str] = set()
            for opt in raw_opts:
                s = str(opt).strip()
                if s and s.lower() not in seen_opts:
                    seen_opts.add(s.lower())
                    cleaned.append(s[:80])
                if len(cleaned) >= 5:
                    break
            if collected_quick_replies is not None:
                collected_quick_replies.clear()
                collected_quick_replies.extend(cleaned)
            return {"ok": True, "options": cleaned}

        if allow_capture and name == "create_task":
            t_title = (args.get("title") or "").strip()
            if not t_title:
                return {"error": "Task title is required"}
            decision = engine.evaluate_before(name, args, default_visibility=default_visibility)
            if not decision.allowed:
                return decision.to_error_payload()
            raw_vis = (args.get("visibility") or default_visibility or "household").strip().lower()
            vis = normalize_circle(raw_vis, "household")
            cl_items = [
                TaskChecklistItem(text=str(x).strip(), done=False)
                for x in (args.get("checklist") or [])
                if str(x).strip()
            ]
            src_doc = None
            if args.get("source_document_id"):
                try:
                    src_doc = UUID(str(args["source_document_id"]))
                except ValueError:
                    src_doc = None
            src_thread = None
            if thread_id:
                try:
                    src_thread = UUID(str(thread_id))
                except ValueError:
                    src_thread = None
            created = create_task(
                TaskCreate(
                    title=t_title,
                    notes=(args.get("notes") or "").strip() or None,
                    checklist=cl_items,
                    priority=args.get("priority") if args.get("priority") in ("low", "normal", "high") else "normal",
                    due_at=_parse_tool_date(args.get("due_at")),
                    recurrence=(args.get("recurrence") or "").strip() or None,
                    assignee=(args.get("assignee") or "").strip() or None,
                    visibility=vis,
                    entities=[str(e).strip() for e in (args.get("entities") or []) if str(e).strip()],
                    source_document_id=src_doc,
                    source_thread_id=src_thread,
                ),
                owner_user=current_user or get_settings().default_user,
            )
            serialized = json.loads(json.dumps(created, default=str))
            if collected_tasks is not None:
                collected_tasks.append(serialized)
            return {"created": True, "task": serialized}

        if allow_capture and name == "list_tasks":
            rows = list_tasks(
                current_user=current_user,
                user_circles=user_circles,
                status=args.get("status") or "active",
                assignee=args.get("assignee"),
                limit=int(args.get("limit", 25)),
            )
            result = {"tasks": rows}
            engine.record_result(name, args, result)
            return result

        if allow_capture and name == "update_task":
            tid = (args.get("task_id") or "").strip()
            if not tid:
                return {"error": "task_id is required"}
            decision = engine.evaluate_before(name, args, default_visibility=default_visibility)
            if not decision.allowed:
                return decision.to_error_payload()
            upd = update_task(
                tid,
                TaskUpdate(
                    status=args.get("status"),
                    due_at=_parse_tool_date(args.get("due_at")) if args.get("due_at") else None,
                    assignee=args.get("assignee"),
                    notes=args.get("notes"),
                ),
                current_user=current_user,
                user_circles=user_circles,
            )
            if not upd:
                return {"error": f"Task {tid} not found"}
            serialized = json.loads(json.dumps(upd, default=str))
            if collected_tasks is not None:
                collected_tasks.append(serialized)
            return {"updated": True, "task": serialized}

        if allow_capture and name == "get_list":
            lname = (args.get("list_name") or "Groceries").strip()
            lst = find_or_create_list_by_name(
                lname,
                current_user=current_user or get_settings().default_user,
                user_circles=user_circles,
            )
            items = list_items_for_list(
                lst["id"],
                current_user=current_user,
                user_circles=user_circles,
                include_checked=bool(args.get("include_checked", False)),
            )
            result = {"list": lst["name"], "items": items or []}
            engine.record_result(name, args, result)
            return result

        if allow_capture and name == "add_list_items":
            decision = engine.evaluate_before(name, args, default_visibility=default_visibility)
            if not decision.allowed:
                return decision.to_error_payload()
            lname = (args.get("list_name") or "Groceries").strip()
            lst = find_or_create_list_by_name(
                lname,
                current_user=current_user or get_settings().default_user,
                user_circles=user_circles,
            )
            raw_items = args.get("items") or []
            parsed_items = [
                ListItemInput(
                    name=str(it.get("name") or "").strip(),
                    quantity=it.get("quantity"),
                    section=it.get("section"),
                    notes=it.get("notes"),
                )
                for it in raw_items
                if isinstance(it, dict) and str(it.get("name") or "").strip()
            ]
            added = add_list_items(
                lst["id"],
                parsed_items,
                added_by=current_user or get_settings().default_user,
                current_user=current_user,
                user_circles=user_circles,
            )
            return {"list": lst["name"], "added_count": len(added or []), "items": added or []}

        if allow_capture and name == "query_pantry":
            rows = list_pantry_items(
                current_user=current_user,
                user_circles=user_circles,
                location=args.get("location"),
                status=args.get("status"),
                search=args.get("search"),
                expiring_within_days=args.get("expiring_within_days"),
                limit=50,
            )
            result = {"pantry_items": rows}
            engine.record_result(name, args, result)
            return result

        if allow_capture and name == "update_pantry":
            pname = (args.get("name") or "").strip()
            if not pname:
                return {"error": "Item name is required"}
            decision = engine.evaluate_before(name, args, default_visibility=default_visibility)
            if not decision.allowed:
                return decision.to_error_payload()
            exp_date = None
            if args.get("expires_at"):
                try:
                    exp_date = date.fromisoformat(str(args["expires_at"])[:10])
                except ValueError:
                    exp_date = None
            loc = args.get("location") if args.get("location") in ("pantry", "fridge", "freezer", "backstock", "garage", "other") else "pantry"
            st = args.get("status") if args.get("status") in ("in_stock", "low", "out") else "in_stock"
            saved = upsert_pantry_item(
                PantryItemCreate(
                    name=pname,
                    location=loc,
                    status=st,
                    quantity_note=args.get("quantity_note"),
                    expires_at=exp_date,
                    source_store=args.get("source_store"),
                    notes=args.get("notes"),
                ),
                current_user=current_user or get_settings().default_user,
                user_circles=user_circles,
            )
            return {"saved": True, "pantry_item": saved}

        if allow_capture and name == "adapt_recipe":
            doc_id = (args.get("document_id") or "").strip()
            note_txt = (args.get("note") or "").strip()
            if not doc_id or not note_txt:
                return {"error": "Both document_id and note are required"}
            decision = engine.evaluate_before(name, args, default_visibility=default_visibility)
            if not decision.allowed:
                return decision.to_error_payload()
            try:
                updated = adapt_recipe(
                    doc_id,
                    note=note_txt,
                    current_user=current_user or get_settings().default_user,
                    user_circles=user_circles,
                    apply_to_recipe=True,
                )
            except ValueError as exc:
                return {"error": str(exc)}
            if not updated:
                return {"error": f"Recipe {doc_id} not found"}
            return {
                "updated": True,
                "document_id": str(updated["id"]),
                "title": updated.get("title"),
                "ingredients": updated.get("ingredients") or [],
                "adaptation": updated.get("adaptation"),
            }

        if allow_capture and name == "search_recipes":
            results = hybrid_search(
                query=args.get("query", question),
                limit=int(args.get("limit", 8)),
                current_user=current_user,
                user_circles=user_circles,
                domain="kitchen",
            )
            for item in results:
                doc_key = str(item["document_id"])
                s3_key = item.get("s3_key")
                sim = float(item["cosine_similarity"]) if item.get("cosine_similarity") is not None else 0.5
                _record_source(
                    doc_key,
                    {
                        "document_id": doc_key,
                        "title": item.get("title"),
                        "doc_date": str(item["doc_date"]) if item.get("doc_date") else None,
                        "s3_key": s3_key,
                        "file_url": f"/api/documents/{doc_key}/file" if s3_key else None,
                        "domain": "kitchen",
                        "_score": sim * 3.0,
                    },
                )
            engine.record_result(name, args, results)
            return results

        if mcp_tool_map and name in mcp_tool_map:
            mcp_tool = mcp_tool_map[name]
            if mcp_tool.requires_confirmation:
                decision = engine.evaluate_before(
                    name,
                    args,
                    is_mcp_mutating=True,
                    default_visibility=default_visibility,
                )
                if not decision.allowed:
                    return decision.to_error_payload()
                action = create_pending_action(
                    owner_user=current_user or get_settings().default_user,
                    tool=mcp_tool,
                    arguments=args,
                    thread_id=thread_id,
                )
                if decision.elevated_risk:
                    base_summary = str(action.get("summary") or mcp_tool.raw_name)
                    flagged_summary = (
                        base_summary
                        if base_summary.startswith("[ELEVATED RISK]")
                        else f"[ELEVATED RISK] {base_summary}"
                    )
                    action = {
                        **action,
                        "summary": flagged_summary,
                        "elevated_risk": True,
                        "policy_warning": decision.policy_warning,
                        "tainted_scopes": list(decision.tainted_scopes),
                    }
                if collected_pending_actions is not None:
                    collected_pending_actions.append(action)
                resp: dict[str, Any] = {
                    "requires_confirmation": True,
                    "action_id": action["id"],
                    "status": "pending",
                    "server": mcp_tool.server_label,
                    "tool": mcp_tool.raw_name,
                    "summary": action["summary"],
                    "message": (
                        "This external action requires explicit user approval and has been queued as an inline "
                        "Approve / Cancel confirmation card. Summarize the exact parameters clearly and invite the user to click Approve or Cancel."
                    ),
                }
                if decision.elevated_risk:
                    resp["elevated_risk"] = True
                    resp["policy_warning"] = decision.policy_warning
                    resp["tainted_scopes"] = list(decision.tainted_scopes)
                    resp["message"] = f"{decision.policy_warning} {resp['message']}"
                return resp
            if mcp_tool.server_name.startswith("connector_"):
                mcp_result = call_registered_connector_tool(
                    server_name=mcp_tool.server_name,
                    tool_name=mcp_tool.raw_name,
                    arguments=args,
                    current_user=current_user or get_settings().default_user,
                    user_circles=user_circles,
                )
            else:
                mcp_result = get_mcp_manager().call_tool(
                    server_name=mcp_tool.server_name,
                    tool_name=mcp_tool.raw_name,
                    arguments=args,
                    current_user=current_user,
                    user_circles=user_circles,
                )
            engine.record_result(name, args, mcp_result, is_mcp=True)
            return mcp_result

        if tool_registry.get(name) is not None:
            spec = tool_registry.get(name)
            if spec and (allow_capture or not spec.capture_only):
                return tool_registry.dispatch(
                    name,
                    args,
                    {
                        "question": question,
                        "current_user": current_user,
                        "user_circles": user_circles,
                        "thread_id": thread_id,
                        "default_visibility": default_visibility,
                        "record_source": _record_source,
                        "collected_captures": collected_captures,
                        "collected_tasks": collected_tasks,
                        "collected_quick_replies": collected_quick_replies,
                        "collected_pending_actions": collected_pending_actions,
                        "collected_meal_plans": collected_meal_plans,
                    },
                )

        return {"error": f"Unknown tool: {name}"}

    return _run_tool


def run_rag_ask(
    question: str,
    history: list[dict[str, str]] | None = None,
    tuning: dict[str, Any] | None = None,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> tuple[str, list[dict[str, Any]], list[str]]:
    llm = get_llm_client()
    if not llm.enabled:
        raise RuntimeError(
            "LLM_API_KEY is not configured yet. Use POST /search for direct retrieval or configure an LLM key."
        )

    collected_sources: dict[str, dict[str, Any]] = {}
    reg_tools = tool_registry.list_schemas(allow_capture=False)
    reg_prompt = tool_registry.system_prompt_snippets()
    profile_prompt = get_household_ai_instructions_prompt()
    combined_prompt = "\n\n".join(p for p in (reg_prompt, profile_prompt) if p) or None
    answer, tool_calls_used = llm.answer_with_tools(
        question=question,
        tool_executor=_build_tool_executor(
            question,
            collected_sources,
            current_user=current_user,
            user_circles=user_circles,
        ),
        people_roster=list_core_entities(),
        history=history,
        tuning=tuning,
        current_user=current_user,
        extra_tools=reg_tools or None,
        extra_system_prompt=combined_prompt,
    )
    answer = _apply_output_guardrails(answer)
    return answer, select_relevant_sources(collected_sources, answer), tool_calls_used


def list_threads(
    owner_user: str,
    include_shared: bool = False,
    include_archived: bool = False,
    limit: int = 50,
) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT
                t.id,
                t.owner_user,
                t.title,
                t.tuning_context,
                t.is_shared,
                t.archived,
                t.created_at,
                t.updated_at,
                COUNT(m.id)::int AS message_count
            FROM chat_threads t
            LEFT JOIN chat_messages m ON m.thread_id = t.id
            WHERE (lower(t.owner_user) = lower(%s) OR (%s AND t.is_shared = true))
              AND (%s OR t.archived = false)
            GROUP BY t.id
            ORDER BY t.updated_at DESC
            LIMIT %s
            """,
            (owner_user, include_shared, include_archived, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def create_thread(owner_user: str, payload: ChatThreadCreate) -> dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute(
            """
            INSERT INTO chat_threads (owner_user, title, tuning_context, is_shared)
            VALUES (%s, %s, %s::jsonb, %s)
            RETURNING id, owner_user, title, tuning_context, is_shared, archived, created_at, updated_at
            """,
            (
                owner_user,
                payload.title.strip() or "New Chat",
                json.dumps(payload.tuning_context or {}),
                payload.is_shared,
            ),
        ).fetchone()
        conn.commit()
    result = dict(row)
    result["message_count"] = 0
    return result


def get_thread(
    thread_id: UUID | str,
    owner_user: str,
    *,
    user_circles: list[str] | None = None,
) -> dict[str, Any] | None:
    with get_conn() as conn:
        thread_row = conn.execute(
            """
            SELECT id, owner_user, title, tuning_context, is_shared, archived, created_at, updated_at
            FROM chat_threads
            WHERE id = %s::uuid
              AND (lower(owner_user) = lower(%s) OR is_shared = true)
            """,
            (str(thread_id), owner_user),
        ).fetchone()
        if not thread_row:
            return None

        messages = conn.execute(
            """
            SELECT id, thread_id, role, content, sources, tool_calls, metadata, created_at
            FROM chat_messages
            WHERE thread_id = %s::uuid
            ORDER BY created_at ASC
            """,
            (str(thread_id),),
        ).fetchall()

    thread = dict(thread_row)
    thread["messages"] = _hydrate_thread_captures(
        [dict(m) for m in messages],
        viewer_user=owner_user,
        viewer_circles=user_circles,
    )
    thread["message_count"] = len(thread["messages"])
    return thread


def update_thread(
    thread_id: UUID | str,
    owner_user: str,
    payload: ChatThreadUpdate,
    *,
    user_circles: list[str] | None = None,
) -> dict[str, Any] | None:
    existing = get_thread(thread_id, owner_user, user_circles=user_circles)
    if not existing or (existing.get("owner_user") or "").strip().lower() != owner_user.strip().lower():
        return None

    updates = payload.model_dump(exclude_unset=True)
    title = (updates["title"].strip() if updates.get("title") else existing["title"])
    tuning_context = (
        updates["tuning_context"]
        if "tuning_context" in updates and updates["tuning_context"] is not None
        else existing["tuning_context"]
    )
    is_shared = (
        updates["is_shared"]
        if "is_shared" in updates and updates["is_shared"] is not None
        else existing["is_shared"]
    )
    archived = (
        updates["archived"]
        if "archived" in updates and updates["archived"] is not None
        else existing["archived"]
    )

    with get_conn() as conn:
        row = conn.execute(
            """
            UPDATE chat_threads
            SET title = %s,
                tuning_context = %s::jsonb,
                is_shared = %s,
                archived = %s
            WHERE id = %s::uuid
              AND lower(owner_user) = lower(%s)
            RETURNING id, owner_user, title, tuning_context, is_shared, archived, created_at, updated_at
            """,
            (title, json.dumps(tuning_context), is_shared, archived, str(thread_id), owner_user),
        ).fetchone()
        conn.commit()
    if not row:
        return None
    result = dict(row)
    result["message_count"] = existing["message_count"]
    return result


def delete_thread(thread_id: UUID | str, owner_user: str) -> bool:
    with get_conn() as conn:
        row = conn.execute(
            """
            DELETE FROM chat_threads
            WHERE id = %s::uuid
              AND lower(owner_user) = lower(%s)
            RETURNING id
            """,
            (str(thread_id), owner_user),
        ).fetchone()
        conn.commit()
    return row is not None


def _collect_chat_tools_and_prompt(
    owner_user: str,
    user_circles: list[str] | None,
    *,
    allow_capture: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, str], str]:
    """Assemble MCP, connector, household-profile, and registered domain tools/prompts."""
    mcp_tools, mcp_tool_map, mcp_prompt = get_mcp_manager().get_tools_for_user(
        owner_user, user_circles
    )
    conn_tools, conn_tool_map, conn_prompt = get_all_connector_tools_for_user(
        owner_user, user_circles=user_circles
    )
    if conn_tools:
        mcp_tools = [*mcp_tools, *conn_tools]
        mcp_tool_map = {**mcp_tool_map, **conn_tool_map}
    profile_prompt = get_household_ai_instructions_prompt()
    reg_tools = tool_registry.list_schemas(allow_capture=allow_capture)
    reg_labels = tool_registry.tool_labels()
    reg_prompt = tool_registry.system_prompt_snippets()
    combined_extra_tools = [*mcp_tools, *reg_tools]
    combined_tool_labels = {
        **reg_labels,
        **{
            t.namespaced_name: (
                f"Preparing approval on {t.server_label}: {t.raw_name.replace('_', ' ')}"
                if t.requires_confirmation
                else f"Checking {t.server_label}: {t.raw_name.replace('_', ' ')}"
            )
            for t in mcp_tool_map.values()
        },
    }
    combined_extra_prompt = "\n\n".join(
        p for p in (mcp_prompt, conn_prompt, profile_prompt, reg_prompt) if p
    )
    return combined_extra_tools, mcp_tool_map, combined_tool_labels, combined_extra_prompt


def post_thread_message(
    thread_id: UUID | str,
    owner_user: str,
    payload: ChatMessageCreate,
    user_circles: list[str] | None = None,
) -> dict[str, Any] | None:
    thread = get_thread(thread_id, owner_user, user_circles=user_circles)
    if not thread:
        return None

    question = payload.content.strip()
    prior_messages = thread["messages"]
    history = _format_history_for_llm(prior_messages)

    msg_tuning = payload.tuning.model_dump(exclude_none=True) if payload.tuning else None
    merged_tuning = _merge_tuning(thread.get("tuning_context"), msg_tuning)
    user_meta = {"tuning": merged_tuning} if merged_tuning else {}

    # 1. Persist user turn first so history is never lost on error
    with get_conn() as conn:
        user_row = conn.execute(
            """
            INSERT INTO chat_messages (thread_id, role, content, metadata)
            VALUES (%s::uuid, 'user', %s, %s::jsonb)
            RETURNING id, thread_id, role, content, sources, tool_calls, metadata, created_at
            """,
            (str(thread_id), question, json.dumps(user_meta)),
        ).fetchone()
        conn.commit()

    llm = get_llm_client()
    if not llm.enabled:
        raise RuntimeError(
            "LLM_API_KEY is not configured yet. Use POST /search for direct retrieval or configure an LLM key."
        )

    collected_sources: dict[str, dict[str, Any]] = {}
    collected_captures: list[dict[str, Any]] = []
    collected_tasks: list[dict[str, Any]] = []
    collected_quick_replies: list[str] = []
    collected_pending_actions: list[dict[str, Any]] = []
    collected_meal_plans: list[dict[str, Any]] = []
    default_vis = normalize_circle(merged_tuning.get("visibility"), "household")
    combined_extra_tools, mcp_tool_map, _, combined_extra_prompt = _collect_chat_tools_and_prompt(
        owner_user,
        user_circles,
        allow_capture=True,
    )
    answer, tool_calls_used = llm.answer_with_tools(
        question=question,
        tool_executor=_build_tool_executor(
            question,
            collected_sources,
            current_user=owner_user,
            user_circles=user_circles,
            thread_id=thread_id,
            default_visibility=default_vis,
            collected_captures=collected_captures,
            collected_tasks=collected_tasks,
            collected_quick_replies=collected_quick_replies,
            collected_pending_actions=collected_pending_actions,
            collected_meal_plans=collected_meal_plans,
            mcp_tool_map=mcp_tool_map,
            allow_capture=True,
        ),
        people_roster=list_core_entities(),
        history=history,
        tuning=merged_tuning or None,
        current_user=owner_user,
        allow_capture=True,
        extra_tools=combined_extra_tools,
        extra_system_prompt=combined_extra_prompt,
    )

    assistant_meta: dict[str, Any] = dict(user_meta)
    answer = _apply_output_guardrails(answer, assistant_meta)

    captured_ids = {str(c.get("document_id")) for c in collected_captures if c.get("document_id")}
    sources = [
        s
        for s in select_relevant_sources(collected_sources, answer)
        if str(s.get("document_id")) not in captured_ids
    ]
    if collected_captures:
        assistant_meta["captures"] = collected_captures
    if collected_tasks:
        assistant_meta["tasks"] = collected_tasks
    if collected_pending_actions:
        assistant_meta["pending_actions"] = collected_pending_actions
    if collected_meal_plans:
        assistant_meta["meal_plans"] = collected_meal_plans
    if collected_quick_replies and not collected_captures:
        assistant_meta["quick_replies"] = collected_quick_replies

    new_title = thread["title"]
    if thread["title"] == "New Chat" and not prior_messages:
        new_title = llm.generate_thread_title(question=question, answer=answer)

    with get_conn() as conn:
        assistant_row = conn.execute(
            """
            INSERT INTO chat_messages (thread_id, role, content, sources, tool_calls, metadata)
            VALUES (%s::uuid, 'assistant', %s, %s::jsonb, %s::jsonb, %s::jsonb)
            RETURNING id, thread_id, role, content, sources, tool_calls, metadata, created_at
            """,
            (
                str(thread_id),
                answer,
                json.dumps(sources),
                json.dumps(tool_calls_used),
                json.dumps(assistant_meta),
            ),
        ).fetchone()

        updated_thread = conn.execute(
            """
            UPDATE chat_threads
            SET title = %s,
                updated_at = now()
            WHERE id = %s::uuid
            RETURNING id, owner_user, title, tuning_context, is_shared, archived, created_at, updated_at
            """,
            (new_title, str(thread_id)),
        ).fetchone()
        conn.commit()

    thread_out = dict(updated_thread)
    thread_out["message_count"] = len(prior_messages) + 2

    return {
        "thread": thread_out,
        "user_message": dict(user_row),
        "assistant_message": dict(assistant_row),
    }


def _sse_frame(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, default=str)}\n\n"


def stream_thread_message(
    thread_id: UUID | str,
    owner_user: str,
    payload: ChatMessageCreate,
    user_circles: list[str] | None = None,
) -> Iterator[str]:
    """Stream SSE progress (`status`), text chunks (`token`), and final persisted turn (`done`)."""
    thread = get_thread(thread_id, owner_user, user_circles=user_circles)
    if not thread:
        yield _sse_frame({"type": "error", "detail": "Chat thread not found"})
        return

    llm = get_llm_client()
    if not llm.enabled:
        yield _sse_frame({"type": "error", "detail": "LLM_API_KEY is not configured yet."})
        return

    question = payload.content.strip()
    prior_messages = thread["messages"]
    history = _format_history_for_llm(prior_messages)

    msg_tuning = payload.tuning.model_dump(exclude_none=True) if payload.tuning else None
    merged_tuning = _merge_tuning(thread.get("tuning_context"), msg_tuning)
    user_meta = {"tuning": merged_tuning} if merged_tuning else {}

    with get_conn() as conn:
        user_row = conn.execute(
            """
            INSERT INTO chat_messages (thread_id, role, content, metadata)
            VALUES (%s::uuid, 'user', %s, %s::jsonb)
            RETURNING id, thread_id, role, content, sources, tool_calls, metadata, created_at
            """,
            (str(thread_id), question, json.dumps(user_meta)),
        ).fetchone()
        conn.commit()

    user_msg = dict(user_row)
    yield _sse_frame({"type": "user_message", "message": user_msg})

    collected_sources: dict[str, dict[str, Any]] = {}
    collected_captures: list[dict[str, Any]] = []
    collected_tasks: list[dict[str, Any]] = []
    collected_quick_replies: list[str] = []
    collected_pending_actions: list[dict[str, Any]] = []
    collected_meal_plans: list[dict[str, Any]] = []
    default_vis = normalize_circle(merged_tuning.get("visibility"), "household")
    combined_extra_tools, mcp_tool_map, mcp_tool_labels, combined_extra_prompt = (
        _collect_chat_tools_and_prompt(
            owner_user,
            user_circles,
            allow_capture=True,
        )
    )
    answer = ""
    tool_calls_used: list[str] = []

    try:
        for ev in llm.stream_answer_with_tools(
            question=question,
            tool_executor=_build_tool_executor(
                question,
                collected_sources,
                current_user=owner_user,
                user_circles=user_circles,
                thread_id=thread_id,
                default_visibility=default_vis,
                collected_captures=collected_captures,
                collected_tasks=collected_tasks,
                collected_quick_replies=collected_quick_replies,
                collected_pending_actions=collected_pending_actions,
            collected_meal_plans=collected_meal_plans,
                mcp_tool_map=mcp_tool_map,
                allow_capture=True,
            ),
            people_roster=list_core_entities(),
            history=history,
            tuning=merged_tuning or None,
            current_user=owner_user,
            allow_capture=True,
            extra_tools=combined_extra_tools,
            extra_tool_labels=mcp_tool_labels,
            extra_system_prompt=combined_extra_prompt,
        ):
            if ev["type"] == "final":
                answer = ev["answer"]
                tool_calls_used = ev["tool_calls_used"]
            else:
                yield _sse_frame(ev)
    except Exception as exc:
        logger.exception("Streaming RAG answer failed for thread %s", thread_id)
        yield _sse_frame({"type": "error", "detail": str(exc)})
        return

    assistant_meta: dict[str, Any] = dict(user_meta)
    answer = _apply_output_guardrails(answer, assistant_meta)

    new_title = thread["title"]
    if thread["title"] == "New Chat" and not prior_messages:
        new_title = llm.generate_thread_title(question=question, answer=answer)

    captured_ids = {str(c.get("document_id")) for c in collected_captures if c.get("document_id")}
    sources_list = [
        s
        for s in select_relevant_sources(collected_sources, answer)
        if str(s.get("document_id")) not in captured_ids
    ]
    if collected_captures:
        assistant_meta["captures"] = collected_captures
    if collected_tasks:
        assistant_meta["tasks"] = collected_tasks
    if collected_pending_actions:
        assistant_meta["pending_actions"] = collected_pending_actions
    if collected_meal_plans:
        assistant_meta["meal_plans"] = collected_meal_plans
    if collected_quick_replies and not collected_captures:
        assistant_meta["quick_replies"] = collected_quick_replies

    with get_conn() as conn:
        assistant_row = conn.execute(
            """
            INSERT INTO chat_messages (thread_id, role, content, sources, tool_calls, metadata)
            VALUES (%s::uuid, 'assistant', %s, %s::jsonb, %s::jsonb, %s::jsonb)
            RETURNING id, thread_id, role, content, sources, tool_calls, metadata, created_at
            """,
            (
                str(thread_id),
                answer,
                json.dumps(sources_list),
                json.dumps(tool_calls_used),
                json.dumps(assistant_meta),
            ),
        ).fetchone()

        updated_thread = conn.execute(
            """
            UPDATE chat_threads
            SET title = %s,
                updated_at = now()
            WHERE id = %s::uuid
            RETURNING id, owner_user, title, tuning_context, is_shared, archived, created_at, updated_at
            """,
            (new_title, str(thread_id)),
        ).fetchone()
        conn.commit()

    thread_out = dict(updated_thread)
    thread_out["message_count"] = len(prior_messages) + 2

    yield _sse_frame(
        {
            "type": "done",
            "thread": thread_out,
            "user_message": user_msg,
            "assistant_message": dict(assistant_row),
        }
    )


def _is_circular_capture(
    *,
    domain: str | None,
    category: str | None,
    title: str | None,
    caption: str | None,
    text: str | None,
    filenames: list[str],
) -> bool:
    """Backwards-compatible helper delegating to the extensible input classifier (fast paths only)."""
    from app.services.input_classifier import classify_capture_input

    fake_atts = [{"filename": fn} for fn in filenames]
    res = classify_capture_input(
        explicit_domain=domain,
        category=category,
        title=title,
        caption=caption,
        text=text,
        attachments=fake_atts,
    )
    return res.domain == "kitchen_deals" and res.method in ("explicit", "keyword")


def capture_in_thread(
    *,
    thread_id: UUID | str,
    owner_user: str,
    user_circles: list[str] | None = None,
    text: str | None = None,
    file_path: Path | None = None,
    filename: str | None = None,
    content_type: str | None = None,
    content_hash: str | None = None,
    size_bytes: int | None = None,
    attachments: list[dict[str, Any]] | None = None,
    title: str | None = None,
    caption: str | None = None,
    category: str | None = None,
    entities: list[str] | None = None,
    doc_date: datetime | None = None,
    visibility: str = "household",
    domain: str = "household",
) -> dict[str, Any] | None:
    """Ingest one or more files/photos or a verbatim note and persist directly inside a chat thread."""
    thread = get_thread(thread_id, owner_user, user_circles=user_circles)
    if not thread:
        return None

    clean_text = (text or "").strip()
    effective_attachments: list[dict[str, Any]] = []
    if attachments:
        effective_attachments.extend(attachments)
    elif file_path is not None:
        effective_attachments.append(
            {
                "file_path": file_path,
                "filename": filename or file_path.name,
                "content_type": content_type,
                "content_hash": content_hash,
                "size_bytes": size_bytes,
            }
        )

    if not effective_attachments and not clean_text:
        raise ValueError("Provide either note text or a file attachment.")

    resolved_vis = normalize_circle(visibility, "household")
    user_meta: dict[str, Any] = {}
    if resolved_vis != "household":
        user_meta["visibility"] = resolved_vis

    # Non-blocking fast path: when async worker queue + BlobStore are enabled, stage uploaded files
    # immediately (< 300ms, zero synchronous LLM calls) so the user can keep navigating freely.
    if effective_attachments:
        from app.config import get_settings
        from app.storage import get_storage

        if get_settings().use_async_worker_queue and get_storage().enabled:
            from app.services.smart_capture import enqueue_smart_capture

            return enqueue_smart_capture(
                thread_id=thread_id,
                thread_title=str(thread["title"]),
                owner_user=owner_user,
                user_circles=user_circles,
                effective_attachments=effective_attachments,
                text=clean_text,
                title=title,
                caption=caption,
                category=category,
                entities=entities,
                doc_date=doc_date,
                visibility=resolved_vis,
                domain=domain,
            )

    # Classify incoming capture so circulars & recipes route cleanly without magic keywords
    from app.services.input_classifier import classify_capture_input

    classification = classify_capture_input(
        explicit_domain=domain,
        category=category,
        visibility=resolved_vis,
        title=title,
        caption=caption,
        text=clean_text,
        attachments=effective_attachments,
    )
    if classification.domain == "kitchen" and (domain or "household") == "household":
        domain = "kitchen"

    attachment_names = [str(a.get("filename") or "") for a in effective_attachments]
    if classification.domain == "kitchen_deals":
        from app.services.kitchen_deals import ingest_circular_deals

        upload_tuples: list[tuple[str, bytes, str]] = []
        for att in effective_attachments[:6]:
            fp = Path(att["file_path"])
            upload_tuples.append(
                (
                    str(att.get("filename") or fp.name),
                    fp.read_bytes(),
                    str(att.get("content_type") or "application/octet-stream"),
                )
            )
        circular_res = ingest_circular_deals(
            files=upload_tuples or None,
            raw_text="\n".join(p for p in (caption, clean_text) if p) or None,
            visibility=resolved_vis,
            current_user=owner_user,
            user_circles=user_circles,
            notify_matches=True,
        )
        store_name = circular_res["store"]
        deal_count = circular_res["imported_count"]
        valid_until = circular_res["valid_until"]
        all_expired = bool(circular_res.get("all_expired"))
        matches = circular_res.get("matches") or []
        deals_preview = circular_res.get("deals") or []

        if len(attachment_names) > 1:
            user_display = f"Uploaded circular ({len(attachment_names)} files: {', '.join(attachment_names)})" + (
                f"\n{clean_text}" if clean_text else ""
            )
        elif len(attachment_names) == 1:
            user_display = f"Uploaded circular: {attachment_names[0]}" + (f"\n{clean_text}" if clean_text else "")
        else:
            user_display = clean_text

        expiry_note = (
            f"Note: printed dates ended **{valid_until}** — enable **Show expired** in Kitchen Deals to view them"
            if all_expired
            else f"auto-expires after **{valid_until}**, kept strictly out of main household records"
        )
        prefix = "Detected **Store Circular / Weekly Deals** — e" if classification.method == "llm" else "E"
        lines = [
            f"{prefix}xtracted **{deal_count} deal{'s' if deal_count != 1 else ''}** from **{store_name}** ({expiry_note})."
        ]
        if matches:
            lines.append("\n**Matches your shopping lists & low pantry items:**")
            for m in matches[:6]:
                price = f" ({m['sale_price']})" if m.get("sale_price") else ""
                reason = ", ".join(m.get("matched_reasons") or [])
                lines.append(f"- **{m['item_name']}**{price} — {reason}")
        if deals_preview:
            lines.append("\n**Highlights:**")
            for d in deals_preview[:6]:
                price = f" — {d['sale_price']}" if d.get("sale_price") else ""
                lines.append(f"- {d['item_name']}{price}")
        lines.append("\n[Open Deals & Meal Plan →](/kitchen?tab=deals)")
        assistant_text = "\n".join(lines)

        new_title = thread["title"]
        if new_title == "New Chat":
            new_title = f"{store_name} Weekly Deals"

        with get_conn() as conn:
            user_row = conn.execute(
                """
                INSERT INTO chat_messages (thread_id, role, content, metadata)
                VALUES (%s::uuid, 'user', %s, %s::jsonb)
                RETURNING id, thread_id, role, content, sources, tool_calls, metadata, created_at
                """,
                (str(thread_id), user_display, json.dumps({**user_meta, "domain": "kitchen_deals"})),
            ).fetchone()
            assistant_row = conn.execute(
                """
                INSERT INTO chat_messages (thread_id, role, content, sources, tool_calls, metadata)
                VALUES (%s::uuid, 'assistant', %s, '[]'::jsonb, %s::jsonb, %s::jsonb)
                RETURNING id, thread_id, role, content, sources, tool_calls, metadata, created_at
                """,
                (
                    str(thread_id),
                    assistant_text,
                    json.dumps(["ingest_circular_deals"]),
                    json.dumps(
                        {
                            "domain": "kitchen_deals",
                            "store": store_name,
                            "imported_count": deal_count,
                            "match_count": len(matches),
                        }
                    ),
                ),
            ).fetchone()
            updated_thread = conn.execute(
                """
                UPDATE chat_threads
                SET title = %s, updated_at = now()
                WHERE id = %s::uuid
                RETURNING id, owner_user, title, tuning_context, is_shared, archived, created_at, updated_at
                """,
                (new_title, str(thread_id)),
            ).fetchone()
            msg_count = conn.execute(
                "SELECT count(*) AS cnt FROM chat_messages WHERE thread_id = %s::uuid",
                (str(thread_id),),
            ).fetchone()["cnt"]
            conn.commit()

        thread_out = dict(updated_thread)
        thread_out["message_count"] = int(msg_count)
        return {
            "thread": thread_out,
            "user_message": dict(user_row),
            "assistant_message": dict(assistant_row),
        }

    results: list[Any] = []
    batch_id: str | None = None

    if effective_attachments:
        is_multi = len(effective_attachments) > 1
        if is_multi:
            batch_id = str(uuid4())
            user_meta["batch_id"] = batch_id

        attachment_meta_list: list[dict[str, Any]] = []
        for att in effective_attachments:
            att_path: Path = att["file_path"]
            safe_name = att.get("filename") or att_path.name
            att_ctype = att.get("content_type")
            att_size = att.get("size_bytes")
            is_image = bool(att_ctype and str(att_ctype).lower().startswith("image/"))
            attachment_meta_list.append(
                {
                    "filename": safe_name,
                    "mime_type": att_ctype,
                    "size_bytes": att_size,
                }
            )
            res = ingest_file_from_path(
                file_path=att_path,
                filename=safe_name,
                content_type=att_ctype,
                content_hash=att.get("content_hash"),
                size_bytes=att_size,
                ingested_by=owner_user,
                owner_user=owner_user,
                visibility=resolved_vis,
                domain=domain,
                # For multi-file bundles, preserve each file's filename as title and share the message text as context caption
                title=None if is_multi else (title or (clean_text if (clean_text and not is_image) else None)),
                caption=(caption or clean_text or None) if is_multi else (caption or (clean_text if (clean_text and is_image) else None)),
                category=category,
                entities=entities,
                doc_date=doc_date,
                priority=1,
                user_circles=user_circles,
            )
            results.append(res)

        user_meta["attachment"] = attachment_meta_list[0]
        if is_multi:
            user_meta["attachments"] = attachment_meta_list
            names_preview = ", ".join(item["filename"] for item in attachment_meta_list)
            user_content = f"Attached {len(attachment_meta_list)} files: {names_preview}" + (
                f"\n{clean_text}" if clean_text else ""
            )
        else:
            user_content = f"Attached {attachment_meta_list[0]['filename']}" + (
                f"\n{clean_text}" if clean_text else ""
            )
    else:
        user_meta["save_verbatim"] = True
        user_content = clean_text
        res = ingest_note(
            NoteIngestRequest(
                text=clean_text,
                title=title,
                doc_date=doc_date,
                ingested_by=owner_user,
                owner_user=owner_user,
                visibility=resolved_vis,
                domain=domain,
                category=category,
                entities=entities or [],
                metadata={"captured_via": "chat_verbatim"},
            ),
            user_circles=user_circles,
        )
        results.append(res)

    capture_dicts = [r.model_dump(mode="json") for r in results]
    scope_note = (
        " (private to you)"
        if resolved_vis == "private"
        else (f" ({resolved_vis} circle)" if resolved_vis != "household" else "")
    )
    if len(results) == 1:
        only = results[0]
        display_title = only.title or (effective_attachments[0]["filename"] if effective_attachments else "your note")
        if only.status in ("queued", "processing"):
            assistant_content = (
                f"Uploaded **{display_title}** to Garage — processing and indexing it in the background. "
                "You can ask questions about it right here once it finishes."
            )
        elif only.deduplicated:
            assistant_content = f"**{display_title}** is already saved in Krakari."
        else:
            assistant_content = f"Saved **{display_title}** to Krakari{scope_note}."
    else:
        queued_count = sum(1 for r in results if r.status in ("queued", "processing"))
        dedup_count = sum(1 for r in results if r.deduplicated)
        display_title = (
            clean_text
            if clean_text
            else f"{effective_attachments[0]['filename']} (+{len(results) - 1} more)"
        )
        if queued_count == len(results):
            assistant_content = (
                f"Uploaded **{len(results)} files** to Garage — processing and indexing them in the background. "
                "You can ask questions about them right here once they finish."
            )
        elif dedup_count == len(results):
            assistant_content = f"All **{len(results)} files** are already saved in Krakari."
        elif queued_count > 0:
            assistant_content = (
                f"Queued **{queued_count} of {len(results)} files** for background processing"
                f"{f' ({dedup_count} already saved)' if dedup_count else ''}{scope_note}."
            )
        else:
            assistant_content = f"Saved **{len(results)} files** to Krakari{scope_note}."

    assistant_meta: dict[str, Any] = {"captures": capture_dicts}
    if batch_id:
        assistant_meta["batch_id"] = batch_id
    prior_messages = thread["messages"]
    new_title = thread["title"]
    if thread["title"] == "New Chat" and not prior_messages:
        new_title = (display_title[:77].rstrip() + "...") if len(display_title) > 80 else display_title

    with get_conn() as conn:
        user_row = conn.execute(
            """
            INSERT INTO chat_messages (thread_id, role, content, metadata)
            VALUES (%s::uuid, 'user', %s, %s::jsonb)
            RETURNING id, thread_id, role, content, sources, tool_calls, metadata, created_at
            """,
            (str(thread_id), user_content, json.dumps(user_meta)),
        ).fetchone()
        assistant_row = conn.execute(
            """
            INSERT INTO chat_messages (thread_id, role, content, sources, tool_calls, metadata)
            VALUES (%s::uuid, 'assistant', %s, '[]'::jsonb, '[]'::jsonb, %s::jsonb)
            RETURNING id, thread_id, role, content, sources, tool_calls, metadata, created_at
            """,
            (str(thread_id), assistant_content, json.dumps(assistant_meta)),
        ).fetchone()
        updated_thread = conn.execute(
            """
            UPDATE chat_threads
            SET title = %s,
                updated_at = now()
            WHERE id = %s::uuid
            RETURNING id, owner_user, title, tuning_context, is_shared, archived, created_at, updated_at
            """,
            (new_title, str(thread_id)),
        ).fetchone()
        conn.commit()

    thread_out = dict(updated_thread)
    thread_out["message_count"] = len(prior_messages) + 2
    return {
        "thread": thread_out,
        "user_message": dict(user_row),
        "assistant_message": dict(assistant_row),
    }
