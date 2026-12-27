"""Kitchen Isolated Recipe Vault: SSRF-Safe Web Importer, JSON-LD Parser, Adaptations & Async Jobs."""

from __future__ import annotations

import hashlib
import html
import ipaddress
import json
import logging
import re
import socket
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse
from uuid import UUID

import httpx
from pgvector import Vector

from app.chunking import chunk_text
from app.config import get_settings
from app.db import get_conn
from app.embeddings import EmbeddingClient
from app.llm import LLMClient
from app.registries import (
    CaptureContext,
    CaptureDomainSpec,
    CaptureOutcome,
    ToolSpec,
    capture_domain_registry,
    tool_registry,
)
from app.schemas import IngestResponse, NoteIngestRequest
from app.services.household import normalize_circle, shared_circles_for_sql
from app.services.ingest import (
    _extract_file_from_path,
    _finalize_document_content,
    _lookup_existing_by_external,
    _lookup_existing_by_hash,
    ingest_content,
    update_document_progress,
)
from app.services.search import get_document_by_id
from app.storage import get_storage

logger = logging.getLogger(__name__)

# =============================================================================
# Recipes Vault (`documents` with `domain = 'kitchen'`)
# =============================================================================
MAX_RECIPE_HTML_BYTES = 2 * 1024 * 1024  # 2 MiB hard streaming cap


def _is_global_public_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return bool(ip_obj.is_global) and not (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_reserved
        or ip_obj.is_multicast
    )


def _validate_public_http_url(raw_url: str) -> str:
    cleaned = raw_url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Recipe URL must be a valid http:// or https:// web address.")

    host = parsed.hostname.lower().rstrip(".")
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(
        (".local", ".internal", ".home", ".svc", ".cluster.local")
    ):
        raise ValueError("Private or local network URLs are not permitted for recipe import.")

    try:
        infos = socket.getaddrinfo(
            host,
            parsed.port or (443 if parsed.scheme == "https" else 80),
            proto=socket.IPPROTO_TCP,
        )
    except OSError as exc:
        raise ValueError(f"Could not resolve hostname '{host}'.") from exc

    if not infos:
        raise ValueError(f"Could not resolve hostname '{host}'.")

    for info in infos:
        ip_str = info[4][0]
        ip_obj = ipaddress.ip_address(ip_str)
        if not _is_global_public_ip(ip_obj):
            raise ValueError("Recipe URL resolves to a non-public network address and cannot be fetched.")

    return cleaned


def _fetch_public_html_safely(
    initial_url: str,
    *,
    headers: dict[str, str],
    max_redirects: int = 5,
    max_bytes: int = MAX_RECIPE_HTML_BYTES,
) -> tuple[str, str]:
    """Fetch HTML while re-validating every redirect hop against SSRF and capping streamed bytes."""
    current_url = _validate_public_http_url(initial_url)
    with httpx.Client(timeout=20.0, follow_redirects=False) as client:
        for _ in range(max_redirects + 1):
            with client.stream("GET", current_url, headers=headers) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    location = resp.headers.get("location")
                    if not location:
                        raise ValueError("Recipe URL returned an incomplete redirect.")
                    next_url = urljoin(str(resp.url), location)
                    current_url = _validate_public_http_url(next_url)
                    continue
                resp.raise_for_status()
                chunks_bytes = bytearray()
                for chunk in resp.iter_bytes(chunk_size=32768):
                    chunks_bytes.extend(chunk)
                    if len(chunks_bytes) >= max_bytes:
                        break
                encoding = resp.encoding or "utf-8"
                page_html = bytes(chunks_bytes[:max_bytes]).decode(encoding, errors="replace")
                return page_html, str(resp.url)
    raise ValueError("Too many redirects while fetching recipe page.")


def _format_iso_duration(raw: str | None) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?", raw.strip().upper())
    if not m:
        return raw.strip()
    days, hours, mins = m.group(1), m.group(2), m.group(3)
    parts: list[str] = []
    if days and int(days):
        parts.append(f"{int(days)}d")
    if hours and int(hours):
        parts.append(f"{int(hours)}h")
    if mins and int(mins):
        parts.append(f"{int(mins)}m")
    return " ".join(parts) or None


def _flatten_instructions(raw: Any) -> list[str]:
    steps: list[str] = []
    if isinstance(raw, str):
        for line in raw.splitlines():
            clean = html.unescape(re.sub(r"<[^>]+>", " ", line)).strip()
            if clean:
                steps.append(clean)
    elif isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, str):
                clean = html.unescape(re.sub(r"<[^>]+>", " ", entry)).strip()
                if clean:
                    steps.append(clean)
            elif isinstance(entry, dict):
                if entry.get("itemListElement"):
                    steps.extend(_flatten_instructions(entry["itemListElement"]))
                elif entry.get("text"):
                    clean = html.unescape(re.sub(r"<[^>]+>", " ", str(entry["text"]))).strip()
                    if clean:
                        steps.append(clean)
    return steps


def _find_jsonld_recipe(obj: Any) -> dict[str, Any] | None:
    if isinstance(obj, list):
        for item in obj:
            found = _find_jsonld_recipe(item)
            if found:
                return found
    elif isinstance(obj, dict):
        t = obj.get("@type")
        types = [t] if isinstance(t, str) else (t if isinstance(t, list) else [])
        if any(str(x).lower() == "recipe" for x in types):
            return obj
        if "@graph" in obj:
            return _find_jsonld_recipe(obj["@graph"])
    return None


def parse_recipe_from_html(page_html: str) -> dict[str, Any] | None:
    """Extract structured schema.org/Recipe JSON-LD from an HTML page (strips blog fluff)."""
    scripts = re.findall(
        r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        page_html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    for raw_json in scripts:
        cleaned = raw_json.strip()
        if not cleaned:
            continue
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError:
            continue
        recipe = _find_jsonld_recipe(parsed)
        if not recipe:
            continue

        title = html.unescape(str(recipe.get("name") or "")).strip()
        description = html.unescape(str(recipe.get("description") or "")).strip()
        raw_ing = recipe.get("recipeIngredient") or recipe.get("ingredients") or []
        ingredients = [
            html.unescape(re.sub(r"<[^>]+>", " ", str(i))).strip()
            for i in (raw_ing if isinstance(raw_ing, list) else [raw_ing])
            if str(i).strip()
        ]
        instructions = _flatten_instructions(recipe.get("recipeInstructions"))
        if not ingredients and not instructions:
            continue

        ryield = recipe.get("recipeYield")
        if isinstance(ryield, list) and ryield:
            servings = str(ryield[0]).strip()
        elif isinstance(ryield, (str, int)):
            servings = str(ryield).strip()
        else:
            servings = None

        raw_keywords = recipe.get("keywords")
        tags: list[str] = []
        if isinstance(raw_keywords, str):
            tags = [k.strip().lower() for k in raw_keywords.split(",") if k.strip()]
        elif isinstance(raw_keywords, list):
            tags = [str(k).strip().lower() for k in raw_keywords if str(k).strip()]

        for field in ("recipeCategory", "recipeCuisine"):
            val = recipe.get(field)
            if isinstance(val, str) and val.strip():
                tags.append(val.strip().lower())
            elif isinstance(val, list):
                tags.extend(str(v).strip().lower() for v in val if str(v).strip())

        return {
            "title": title or None,
            "description": description or None,
            "prep_time": _format_iso_duration(recipe.get("prepTime")),
            "cook_time": _format_iso_duration(recipe.get("cookTime")),
            "total_time": _format_iso_duration(recipe.get("totalTime")),
            "servings": servings,
            "ingredients": ingredients,
            "instructions": instructions,
            "tags": sorted(set(tags))[:10],
        }
    return None


def _render_recipe_markdown(
    recipe: dict[str, Any],
    source_url: str | None = None,
    notes: str | None = None,
    adaptations: list[dict[str, Any]] | None = None,
) -> str:
    lines: list[str] = []
    if recipe.get("title"):
        lines.append(f"# {recipe['title']}")
    meta_bits: list[str] = []
    if recipe.get("prep_time"):
        meta_bits.append(f"Prep: {recipe['prep_time']}")
    if recipe.get("cook_time"):
        meta_bits.append(f"Cook: {recipe['cook_time']}")
    if recipe.get("total_time"):
        meta_bits.append(f"Total: {recipe['total_time']}")
    if recipe.get("servings"):
        meta_bits.append(f"Servings: {recipe['servings']}")
    if meta_bits:
        lines.append(" · ".join(meta_bits))
    if recipe.get("description"):
        lines.append(f"\n{recipe['description']}")
    if recipe.get("ingredients"):
        lines.append("\n## Ingredients")
        for ing in recipe["ingredients"]:
            lines.append(f"- {ing}")
    if recipe.get("instructions"):
        lines.append("\n## Instructions")
        for idx, step in enumerate(recipe["instructions"], start=1):
            lines.append(f"{idx}. {step}")

    note_entries: list[str] = []
    for ad in adaptations or []:
        summary = str(ad.get("summary") or ad.get("note") or "").strip()
        if summary:
            prefix = "**Tweak:** " if ad.get("mutated") else ""
            note_entries.append(f"- {prefix}{summary}")
    if notes and notes.strip():
        note_entries.append(f"- {notes.strip()}")
    if note_entries:
        heading = "## Family Adaptations & Notes" if any(a.get("mutated") for a in (adaptations or [])) else "## Family Notes"
        lines.append(f"\n{heading}\n" + "\n".join(note_entries))

    if source_url:
        lines.append(f"\nSource: {source_url}")
    return "\n".join(lines).strip()


def apply_recipe_note_or_tweak(
    recipe: dict[str, Any],
    note: str,
    *,
    apply_to_recipe: bool = True,
    llm: LLMClient | None = None,
    added_by: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Apply a family tweak or note to a recipe dict, mutating ingredients/steps when appropriate
    while preserving the original recipe quantities in `original_ingredients` and `change_summary`."""
    clean_note = note.strip()
    updated = dict(recipe)
    updated["ingredients"] = list(recipe.get("ingredients") or [])
    updated["instructions"] = list(recipe.get("instructions") or [])

    adaptation: dict[str, Any] = {
        "note": clean_note,
        "summary": clean_note,
        "mutated": False,
        "added_by": added_by,
        "added_at": datetime.now(timezone.utc).isoformat(),
    }

    if not apply_to_recipe or not clean_note:
        return updated, adaptation

    client = llm or LLMClient()
    if not client.enabled:
        return updated, adaptation

    mod = client.apply_recipe_modification(updated, clean_note)
    if not mod:
        return updated, adaptation

    mutated = bool(mod.get("mutated"))
    if mutated:
        if "original_ingredients" not in updated or not updated.get("original_ingredients"):
            updated["original_ingredients"] = list(recipe.get("ingredients") or [])
        if "original_instructions" not in updated or not updated.get("original_instructions"):
            updated["original_instructions"] = list(recipe.get("instructions") or [])
        new_ings = [str(x).strip() for x in (mod.get("ingredients") or []) if str(x).strip()]
        if new_ings:
            updated["ingredients"] = new_ings
        new_steps = [str(x).strip() for x in (mod.get("instructions") or []) if str(x).strip()]
        if new_steps:
            updated["instructions"] = new_steps
        for field in ("prep_time", "cook_time", "total_time", "servings"):
            if mod.get(field):
                updated[field] = str(mod[field]).strip()

    summary = str(mod.get("change_summary") or clean_note).strip()
    adaptation["summary"] = summary
    adaptation["mutated"] = mutated
    return updated, adaptation


def _extract_instructions_from_document(doc: dict[str, Any]) -> list[str]:
    meta = doc.get("metadata") or {}
    rec_meta = meta.get("recipe") if isinstance(meta, dict) else None
    if isinstance(rec_meta, dict) and isinstance(rec_meta.get("instructions"), list):
        items = [str(x).strip() for x in rec_meta["instructions"] if str(x).strip()]
        if items:
            return items
    raw = (doc.get("raw_text") or "").strip()
    m = re.search(
        r"##\s*Instructions\s*\n(.*?)(?:\n##\s|\nSource:\s|\Z)",
        raw,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if m:
        steps = []
        for line in m.group(1).splitlines():
            cleaned = re.sub(r"^\s*(?:\d+[.)]|[-*•])\s*", "", line).strip()
            if cleaned:
                steps.append(cleaned)
        if steps:
            return steps
    return []


def extract_ingredients_from_document(doc: dict[str, Any]) -> list[str]:
    """Pull clean ingredient lines from a recipe document's metadata or Markdown text."""
    meta = doc.get("metadata") or {}
    rec_meta = meta.get("recipe") if isinstance(meta, dict) else None
    if isinstance(rec_meta, dict) and isinstance(rec_meta.get("ingredients"), list):
        items = [str(x).strip() for x in rec_meta["ingredients"] if str(x).strip()]
        if items:
            return items

    raw = (doc.get("raw_text") or "").strip()
    if not raw:
        return []
    m = re.search(
        r"##\s*Ingredients\s*\n(.*?)(?:\n##\s|\Z)",
        raw,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if m:
        lines = []
        for line in m.group(1).splitlines():
            cleaned = re.sub(r"^\s*[-*•\d.)]+\s*", "", line).strip()
            if cleaned:
                lines.append(cleaned)
        if lines:
            return lines
    return []


def _friendly_url_title(raw_url: str) -> str:
    """Derive a clean readable placeholder title from a recipe URL while importing in background."""
    parsed = urlparse(raw_url)
    segments = [s for s in (parsed.path or "").split("/") if s.strip()]
    slug = segments[-1] if segments else (parsed.hostname or "Imported Recipe")
    slug = re.sub(r"\.[a-z0-9]{2,5}$", "", slug, flags=re.IGNORECASE)
    slug = re.sub(r"[-_]\d{5,}$", "", slug)
    cleaned = re.sub(r"[-_+]+", " ", slug).strip()
    if len(cleaned) >= 3:
        return cleaned.title()[:120]
    return (parsed.hostname or "Imported Recipe").replace("www.", "")


def _enqueue_recipe_job(
    *,
    job_type: str,
    placeholder_title: str,
    placeholder_hash: str,
    current_user: str,
    visibility: str,
    tags: list[str],
    import_payload: dict[str, Any],
    external_source: str | None = None,
    external_id: str | None = None,
    external_url: str | None = None,
    priority: int = 1,
) -> IngestResponse:
    resolved_vis = normalize_circle(visibility, "household")
    init_detail = {"message": "Queued for recipe import…", "percent": 5}
    merged_tags = sorted({*(t.strip().lower() for t in tags if t.strip()), "recipe"})
    meta = {"recipe_import": import_payload}
    with get_conn() as conn:
        row = conn.execute(
            """
            INSERT INTO documents (
                source_type, title, raw_text, mime_type, content_hash,
                ingested_by, category, tags, metadata,
                visibility, domain, owner_user,
                external_source, external_id, external_url,
                status, progress_stage, progress_detail
            )
            VALUES (
                'note', %s, '', 'text/markdown', %s,
                %s, 'recipe', %s, %s::jsonb,
                %s, 'kitchen', %s,
                %s, %s, %s,
                'queued', 'queued', %s::jsonb
            )
            RETURNING id
            """,
            (
                placeholder_title,
                placeholder_hash,
                current_user,
                merged_tags,
                json.dumps(meta),
                resolved_vis,
                current_user,
                external_source,
                external_id,
                external_url,
                json.dumps(init_detail),
            ),
        ).fetchone()
        doc_id = row["id"]
        conn.execute(
            """
            INSERT INTO ingest_jobs (document_id, job_type, status, priority)
            VALUES (%s::uuid, %s, 'queued', %s)
            """,
            (str(doc_id), job_type, priority),
        )
        conn.commit()

    return IngestResponse(
        document_id=doc_id,
        deduplicated=False,
        status="queued",
        progress_stage="queued",
        progress_detail=init_detail,
        visibility=resolved_vis,
        domain="kitchen",
        owner_user=current_user,
        external_source=external_source,
        external_id=external_id,
        external_url=external_url,
        title=placeholder_title,
        category="recipe",
        tags=merged_tags,
    )


def _execute_recipe_url_import(
    *,
    safe_url: str,
    current_user: str,
    title: str | None = None,
    notes: str | None = None,
    apply_notes: bool = True,
    tags: list[str] | None = None,
    visibility: str = "household",
    existing_doc_id: UUID | None = None,
    progress_cb: Any = None,
) -> IngestResponse:
    if progress_cb:
        progress_cb("fetching", {"message": "Fetching recipe webpage…", "percent": 20})

    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; FamilyBrainRecipeBot/1.0)",
        "Accept": "text/html,application/xhtml+xml",
    }
    try:
        page_html, final_url = _fetch_public_html_safely(safe_url, headers=headers)
    except httpx.HTTPError as exc:
        raise ValueError(f"Could not fetch recipe page: {exc}") from exc

    if progress_cb:
        progress_cb("parsing", {"message": "Extracting ingredients & instructions…", "percent": 45})

    parsed = parse_recipe_from_html(page_html)
    if not parsed:
        # Fallback: strip HTML tags and ask LLM to distill into clean recipe JSON
        plain = re.sub(
            r"<(script|style|nav|footer|header)[^>]*>.*?</\1>",
            " ",
            page_html,
            flags=re.IGNORECASE | re.DOTALL,
        )
        plain = html.unescape(re.sub(r"<[^>]+>", "\n", plain))
        plain = re.sub(r"\n{3,}", "\n\n", plain).strip()[:16000]
        llm = LLMClient()
        if llm.enabled and plain:
            parsed = llm.extract_recipe_structured(plain)
        if not parsed:
            raise ValueError(
                "Could not find a structured recipe on that page. Try pasting the recipe text or uploading a screenshot instead."
            )

    final_title = (
        title or parsed.get("title") or _friendly_url_title(final_url) or "Imported Recipe"
    ).strip()
    parsed["title"] = final_title

    adaptations: list[dict[str, Any]] = []
    if notes and notes.strip():
        if progress_cb:
            progress_cb("adapting", {"message": "Applying your family tweak…", "percent": 65})
        parsed, adaptation = apply_recipe_note_or_tweak(
            parsed,
            notes.strip(),
            apply_to_recipe=apply_notes,
            added_by=current_user,
        )
        adaptations.append(adaptation)

    md_text = _render_recipe_markdown(parsed, source_url=final_url, adaptations=adaptations)
    merged_tags = sorted(
        set([*(parsed.get("tags") or []), *(t.strip().lower() for t in (tags or []) if t.strip()), "recipe"])
    )
    content_hash = hashlib.sha256(f"recipe_url:{final_url}:{md_text}".encode("utf-8")).hexdigest()

    recipe_meta: dict[str, Any] = {
        "description": parsed.get("description"),
        "prep_time": parsed.get("prep_time"),
        "cook_time": parsed.get("cook_time"),
        "total_time": parsed.get("total_time"),
        "servings": parsed.get("servings"),
        "ingredients": parsed.get("ingredients") or [],
        "instructions": parsed.get("instructions") or [],
        "source_url": final_url,
        "adaptations": adaptations,
    }
    if parsed.get("original_ingredients"):
        recipe_meta["original_ingredients"] = parsed["original_ingredients"]
    if parsed.get("original_instructions"):
        recipe_meta["original_instructions"] = parsed["original_instructions"]

    if existing_doc_id is not None:
        return _finalize_document_content(
            existing_doc_id=existing_doc_id,
            source_type="note",
            raw_text=md_text,
            content_hash=content_hash,
            title=final_title,
            ingested_by=current_user,
            owner_user=current_user,
            category="recipe",
            tags=merged_tags,
            metadata={"recipe": recipe_meta},
            mime_type="text/markdown",
            visibility=normalize_circle(visibility, "household"),
            domain="kitchen",
            external_source="recipe_url",
            external_id=safe_url,
            external_url=final_url,
            replace_children=True,
            progress_cb=progress_cb,
        )

    return ingest_content(
        source_type="note",
        raw_text=md_text,
        content_hash=content_hash,
        title=final_title,
        ingested_by=current_user,
        owner_user=current_user,
        category="recipe",
        tags=merged_tags,
        metadata={"recipe": recipe_meta},
        mime_type="text/markdown",
        visibility=normalize_circle(visibility, "household"),
        domain="kitchen",
        external_source="recipe_url",
        external_id=safe_url,
        external_url=final_url,
    )


def _execute_recipe_note_import(
    *,
    clean_text: str,
    current_user: str,
    title: str | None = None,
    tags: list[str] | None = None,
    visibility: str = "household",
    existing_doc_id: UUID | None = None,
    progress_cb: Any = None,
) -> IngestResponse:
    if progress_cb:
        progress_cb("parsing", {"message": "Structuring recipe ingredients & steps…", "percent": 35})

    parsed: dict[str, Any] | None = None
    llm = LLMClient()
    if llm.enabled:
        parsed = llm.extract_recipe_structured(clean_text)

    if parsed and (parsed.get("ingredients") or parsed.get("instructions")):
        final_title = (title or parsed.get("title") or clean_text.splitlines()[0][:80]).strip()
        parsed["title"] = final_title
        md_text = _render_recipe_markdown(parsed)
        recipe_meta = {
            "description": parsed.get("description"),
            "prep_time": parsed.get("prep_time"),
            "cook_time": parsed.get("cook_time"),
            "total_time": parsed.get("total_time"),
            "servings": parsed.get("servings"),
            "ingredients": parsed.get("ingredients") or [],
            "instructions": parsed.get("instructions") or [],
        }
        merged_tags = sorted(
            set([*(parsed.get("tags") or []), *(t.strip().lower() for t in (tags or []) if t.strip()), "recipe"])
        )
    else:
        final_title = (title or clean_text.splitlines()[0][:80]).strip()
        md_text = clean_text
        recipe_meta = {"ingredients": extract_ingredients_from_document({"raw_text": clean_text})}
        merged_tags = sorted(set([*(t.strip().lower() for t in (tags or []) if t.strip()), "recipe"]))

    content_hash = hashlib.sha256(f"recipe_note:{md_text}".encode("utf-8")).hexdigest()

    if existing_doc_id is not None:
        return _finalize_document_content(
            existing_doc_id=existing_doc_id,
            source_type="note",
            raw_text=md_text,
            content_hash=content_hash,
            title=final_title,
            ingested_by=current_user,
            owner_user=current_user,
            category="recipe",
            tags=merged_tags,
            metadata={"recipe": recipe_meta},
            mime_type="text/markdown",
            visibility=normalize_circle(visibility, "household"),
            domain="kitchen",
            replace_children=True,
            progress_cb=progress_cb,
        )

    return ingest_content(
        source_type="note",
        raw_text=md_text,
        content_hash=content_hash,
        title=final_title,
        ingested_by=current_user,
        owner_user=current_user,
        category="recipe",
        tags=merged_tags,
        metadata={"recipe": recipe_meta},
        mime_type="text/markdown",
        visibility=normalize_circle(visibility, "household"),
        domain="kitchen",
    )


def import_recipe_from_url(
    *,
    url: str,
    current_user: str,
    title: str | None = None,
    notes: str | None = None,
    apply_notes: bool = True,
    tags: list[str] | None = None,
    visibility: str = "household",
    force_async: bool = False,
    user_circles: list[str] | None = None,
) -> IngestResponse:
    safe_url = _validate_public_http_url(url)
    existing = _lookup_existing_by_external(
        "recipe_url",
        safe_url,
        current_user=current_user,
        user_circles=user_circles,
    )
    if existing:
        return existing

    if force_async or get_settings().use_async_worker_queue:
        placeholder_title = (title or _friendly_url_title(safe_url)).strip()
        placeholder_hash = hashlib.sha256(f"queued_recipe_url:{safe_url}".encode("utf-8")).hexdigest()
        return _enqueue_recipe_job(
            job_type="import_recipe_url",
            placeholder_title=placeholder_title,
            placeholder_hash=placeholder_hash,
            current_user=current_user,
            visibility=visibility,
            tags=tags or [],
            import_payload={
                "kind": "url",
                "url": safe_url,
                "title": title,
                "notes": notes,
                "apply_notes": apply_notes,
                "tags": tags or [],
            },
            external_source="recipe_url",
            external_id=safe_url,
            external_url=safe_url,
            priority=1,
        )

    return _execute_recipe_url_import(
        safe_url=safe_url,
        current_user=current_user,
        title=title,
        notes=notes,
        apply_notes=apply_notes,
        tags=tags,
        visibility=visibility,
    )


def process_queued_recipe(doc_id: UUID | str) -> IngestResponse:
    """Worker entrypoint for `import_recipe_url` and `import_recipe_note` jobs."""
    with get_conn() as conn:
        doc = conn.execute(
            """
            SELECT id, title, raw_text, ingested_by, owner_user, visibility, tags,
                   metadata, external_url
            FROM documents
            WHERE id = %s::uuid
            """,
            (str(doc_id),),
        ).fetchone()

    if not doc:
        raise ValueError(f"Queued recipe document {doc_id} no longer exists")

    meta = dict(doc["metadata"] or {})
    imp = meta.get("recipe_import") if isinstance(meta.get("recipe_import"), dict) else {}
    kind = str(imp.get("kind") or ("url" if doc.get("external_url") else "note")).lower()
    owner = doc.get("owner_user") or doc.get("ingested_by") or get_settings().default_user
    vis = doc.get("visibility") or "household"
    tags = imp.get("tags") if isinstance(imp.get("tags"), list) else (doc.get("tags") or [])

    def _progress(stage: str, detail: dict[str, Any]) -> None:
        update_document_progress(doc["id"], stage, detail, status="processing")

    if kind == "url":
        raw_url = str(imp.get("url") or doc.get("external_url") or "").strip()
        if not raw_url:
            raise ValueError("Queued recipe URL job is missing its URL.")
        safe_url = _validate_public_http_url(raw_url)
        return _execute_recipe_url_import(
            safe_url=safe_url,
            current_user=owner,
            title=imp.get("title"),
            notes=imp.get("notes"),
            apply_notes=bool(imp.get("apply_notes", True)),
            tags=tags,
            visibility=vis,
            existing_doc_id=doc["id"],
            progress_cb=_progress,
        )

    clean_text = str(imp.get("text") or doc.get("raw_text") or "").strip()
    if not clean_text:
        raise ValueError("Queued recipe note job has no text content.")
    return _execute_recipe_note_import(
        clean_text=clean_text,
        current_user=owner,
        title=imp.get("title"),
        tags=tags,
        visibility=vis,
        existing_doc_id=doc["id"],
        progress_cb=_progress,
    )


def adapt_recipe(
    document_id: UUID | str,
    *,
    note: str,
    current_user: str,
    user_circles: list[str] | None = None,
    apply_to_recipe: bool = True,
) -> dict[str, Any] | None:
    """Apply a family tweak or note to an already-saved Kitchen recipe, updating ingredients/steps
    while recording original quantities under Family Adaptations & Notes and re-indexing chunks."""
    doc = get_document_by_id(document_id, current_user=current_user, user_circles=user_circles)
    if not doc:
        return None
    if (doc.get("domain") or "household") != "kitchen":
        raise ValueError("Only Kitchen recipes can be adapted with this endpoint.")

    clean_note = note.strip()
    if not clean_note:
        raise ValueError("Provide a tweak or family note.")

    doc_meta = dict(doc.get("metadata") or {})
    rec_meta = dict(doc_meta.get("recipe") or {})
    recipe_state: dict[str, Any] = {
        "title": doc.get("title") or "Recipe",
        "description": rec_meta.get("description"),
        "prep_time": rec_meta.get("prep_time"),
        "cook_time": rec_meta.get("cook_time"),
        "total_time": rec_meta.get("total_time"),
        "servings": rec_meta.get("servings"),
        "ingredients": extract_ingredients_from_document(doc),
        "instructions": _extract_instructions_from_document(doc),
    }
    if rec_meta.get("original_ingredients"):
        recipe_state["original_ingredients"] = list(rec_meta["original_ingredients"])
    if rec_meta.get("original_instructions"):
        recipe_state["original_instructions"] = list(rec_meta["original_instructions"])

    existing_adaptations: list[dict[str, Any]] = list(rec_meta.get("adaptations") or [])
    # Preserve any pre-existing plain ## Family Notes section from recipes imported before adaptations existed
    if not existing_adaptations and doc.get("raw_text"):
        m_notes = re.search(
            r"##\s*Family Notes\s*\n(.*?)(?:\n##\s|\nSource:\s|\Z)",
            doc["raw_text"],
            flags=re.IGNORECASE | re.DOTALL,
        )
        if m_notes:
            for line in m_notes.group(1).splitlines():
                cleaned = re.sub(r"^\s*[-*•]\s*", "", line).strip()
                if cleaned:
                    existing_adaptations.append({"note": cleaned, "summary": cleaned, "mutated": False})

    updated_recipe, new_adaptation = apply_recipe_note_or_tweak(
        recipe_state,
        clean_note,
        apply_to_recipe=apply_to_recipe,
        added_by=current_user,
    )
    existing_adaptations.append(new_adaptation)

    source_url = rec_meta.get("source_url") or doc.get("external_url")
    md_text = _render_recipe_markdown(
        updated_recipe,
        source_url=source_url,
        adaptations=existing_adaptations,
    )

    new_rec_meta: dict[str, Any] = {
        **rec_meta,
        "description": updated_recipe.get("description"),
        "prep_time": updated_recipe.get("prep_time"),
        "cook_time": updated_recipe.get("cook_time"),
        "total_time": updated_recipe.get("total_time"),
        "servings": updated_recipe.get("servings"),
        "ingredients": updated_recipe.get("ingredients") or [],
        "instructions": updated_recipe.get("instructions") or [],
        "source_url": source_url,
        "adaptations": existing_adaptations,
    }
    if updated_recipe.get("original_ingredients"):
        new_rec_meta["original_ingredients"] = updated_recipe["original_ingredients"]
    if updated_recipe.get("original_instructions"):
        new_rec_meta["original_instructions"] = updated_recipe["original_instructions"]
    doc_meta["recipe"] = new_rec_meta

    # Re-embed updated recipe text so Kitchen RAG search reflects the new flour/ingredients & notes
    chunks = chunk_text(md_text)
    embedder = EmbeddingClient()
    embeddings: list[list[float]] = []
    if chunks:
        try:
            embeddings = embedder.embed_documents(chunks)
        except Exception:
            logger.warning("Re-embedding adapted recipe failed; keeping updated text without re-embedding", exc_info=True)
            embeddings = []

    with get_conn() as conn:
        row = conn.execute(
            """
            UPDATE documents
            SET raw_text = %s,
                metadata = %s::jsonb,
                updated_at = now()
            WHERE id = %s::uuid
            RETURNING id, source_type, title, summary, raw_text, category, tags, metadata,
                      s3_key, mime_type, visibility, domain, owner_user, external_url,
                      status, progress_stage, progress_detail, ingested_at, updated_at
            """,
            (md_text, json.dumps(doc_meta), str(document_id)),
        ).fetchone()
        if embeddings and len(embeddings) == len(chunks):
            conn.execute("DELETE FROM chunks WHERE document_id = %s::uuid", (str(document_id),))
            for idx, (chunk_str, vec) in enumerate(zip(chunks, embeddings)):
                conn.execute(
                    """
                    INSERT INTO chunks (document_id, chunk_index, content, embedding, embedding_model)
                    VALUES (%s::uuid, %s, %s, %s, %s)
                    """,
                    (str(document_id), idx, chunk_str, Vector(vec), embedder.model),
                )
        conn.commit()

    if not row:
        return None
    out = dict(row)
    if out.get("s3_key"):
        out["file_url"] = f"/api/documents/{out['id']}/file"
    out["ingredients"] = extract_ingredients_from_document(out)
    out["adaptation"] = new_adaptation
    return out


def save_recipe_note(
    *,
    text: str,
    current_user: str,
    title: str | None = None,
    tags: list[str] | None = None,
    visibility: str = "household",
    force_async: bool = False,
) -> IngestResponse:
    clean_text = text.strip()
    raw_hash = hashlib.sha256(f"queued_recipe_note:{clean_text}".encode("utf-8")).hexdigest()
    existing = _lookup_existing_by_hash(raw_hash)
    if existing:
        return existing

    if force_async or get_settings().use_async_worker_queue:
        placeholder_title = (title or clean_text.splitlines()[0][:80] or "New Recipe").strip()
        return _enqueue_recipe_job(
            job_type="import_recipe_note",
            placeholder_title=placeholder_title,
            placeholder_hash=raw_hash,
            current_user=current_user,
            visibility=visibility,
            tags=tags or [],
            import_payload={
                "kind": "note",
                "text": clean_text,
                "title": title,
                "tags": tags or [],
            },
            priority=1,
        )

    return _execute_recipe_note_import(
        clean_text=clean_text,
        current_user=current_user,
        title=title,
        tags=tags,
        visibility=visibility,
    )


def list_recipes(
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    search: str | None = None,
    tag: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    allowed_circles = shared_circles_for_sql(user_circles)
    clauses = [
        "COALESCE(domain, 'household') = 'kitchen'",
        "(visibility = ANY(%s::text[]) OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, ingested_by, '')) = lower(%s)))",
    ]
    params: list[Any] = [allowed_circles, current_user, current_user]

    if search and search.strip():
        q = f"%{search.strip()}%"
        clauses.append("(COALESCE(title, '') ILIKE %s OR COALESCE(summary, '') ILIKE %s OR raw_text ILIKE %s)")
        params.extend([q, q, q])
    if tag and tag.strip():
        clauses.append("EXISTS (SELECT 1 FROM unnest(tags) AS t WHERE lower(t) = lower(%s))")
        params.append(tag.strip())

    params.append(limit)
    with get_conn() as conn:
        rows = conn.execute(
            f"""
            SELECT
                id, source_type, title, summary, raw_text, category, tags, metadata,
                s3_key, mime_type, visibility, domain, owner_user, external_url,
                status, progress_stage, progress_detail, error_message, ingested_at, updated_at
            FROM documents
            WHERE {' AND '.join(clauses)}
            ORDER BY ingested_at DESC
            LIMIT %s
            """,
            tuple(params),
        ).fetchall()

    results: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        if item.get("s3_key"):
            item["file_url"] = f"/api/documents/{item['id']}/file"
        item["ingredients"] = extract_ingredients_from_document(item)
        results.append(item)
    return results


# ---------------------------------------------------------------------------
# Register `import_recipe_url` in ToolRegistry so Chat can save web recipes
# ---------------------------------------------------------------------------


def _tool_import_recipe_url(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    url = str(args.get("url") or "").strip()
    if not url:
        return {"ok": False, "error": "url is required"}
    current_user = str(ctx.get("current_user") or get_settings().default_user or "Admin")
    vis = str(ctx.get("default_visibility") or "household")
    try:
        res = import_recipe_from_url(
            url=url,
            current_user=current_user,
            title=args.get("title"),
            visibility=vis,
        )
        return {
            "ok": True,
            "document_id": str(res.document_id),
            "title": res.title,
            "status": res.status,
            "url": url,
            "kitchen_link": f"/kitchen?tab=recipes&recipe={res.document_id}",
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


tool_registry.register(
    ToolSpec(
        name="import_recipe_url",
        domain="kitchen",
        label="Importing recipe from web URL",
        prompt_snippet=(
            "- **Save Web Recipe URL (`import_recipe_url`):** When the user pastes or shares a recipe URL "
            "and wants to save/import it into their Kitchen Recipe Vault, call `import_recipe_url` instead of `save_note`."
        ),
        schema={
            "type": "function",
            "function": {
                "name": "import_recipe_url",
                "description": "Import a recipe from a web URL into the isolated Kitchen Recipes Vault (strips blog fluff and extracts structured ingredients & steps).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string", "description": "Full http(s) recipe URL to import."},
                        "title": {"type": "string", "description": "Optional custom recipe title."},
                    },
                    "required": ["url"],
                },
            },
        },
        handler=_tool_import_recipe_url,
    )
)


# ---------------------------------------------------------------------------
# Self-contained Capture Domain Plugin (`kitchen` Recipes Vault)
# ---------------------------------------------------------------------------


def _source_type_for_recipe_attachment(filename: str, mime: str) -> str:
    lower_name = filename.lower()
    lower_mime = mime.lower()
    if lower_name.endswith(".pdf") or "pdf" in lower_mime:
        return "pdf"
    if lower_mime.startswith("image/") or lower_name.endswith((".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif")):
        return "photo"
    return "note"


def _handle_kitchen_recipe_capture(ctx: CaptureContext) -> CaptureOutcome:
    """Capture domain handler for `kitchen`: extract structured recipe metadata from PDFs, photos, or text."""
    from app.services.capture_router import (
        _invoke_note_ingester,
        _serialize_capture_result,
        handle_document_capture,
    )

    if ctx.progress_cb:
        ctx.progress_cb("extracting", {"message": "Detected Kitchen Recipe — extracting ingredients & steps…", "percent": 40})

    text_parts: list[str] = []
    if ctx.caption and ctx.caption.strip():
        text_parts.append(ctx.caption.strip())
    if ctx.text and ctx.text.strip():
        text_parts.append(ctx.text.strip())

    first_att_info: dict[str, Any] | None = None
    for idx, att in enumerate(ctx.attachments):
        fp = Path(att["file_path"])
        filename = str(att.get("filename") or fp.name)[:180]
        mime = str(att.get("content_type") or "application/octet-stream").lower()
        if first_att_info is None:
            first_att_info = {"path": fp, "filename": filename, "mime": mime, "content_hash": att.get("content_hash")}
        if fp.is_file():
            try:
                extracted, _, _ = _extract_file_from_path(fp, filename, mime, progress_cb=ctx.progress_cb)
                if extracted and extracted.strip():
                    text_parts.append(extracted.strip())
            except Exception:
                logger.warning("Recipe text extraction failed for attachment %s", filename, exc_info=True)
        if ctx.progress_cb and ctx.attachments:
            pct = 40 + int(25 * ((idx + 1) / len(ctx.attachments)))
            ctx.progress_cb("extracting", {"message": f"Read {idx + 1}/{len(ctx.attachments)} recipe file(s)…", "percent": pct})

    combined_text = "\n\n".join(p for p in text_parts if p).strip()
    if not combined_text:
        return handle_document_capture(ctx)

    if ctx.progress_cb:
        ctx.progress_cb("parsing", {"message": "Structuring recipe title, ingredients & steps…", "percent": 70})

    parsed: dict[str, Any] | None = None
    try:
        llm = LLMClient()
        if llm.enabled:
            parsed = llm.extract_recipe_structured(combined_text)
    except Exception:
        logger.warning("Structured recipe extraction failed; falling back to heuristic parser", exc_info=True)

    explicit_title = (ctx.title or "").strip()
    if explicit_title.lower().startswith("email:"):
        explicit_title = ""

    if parsed and (parsed.get("ingredients") or parsed.get("instructions")):
        final_title = (
            str(parsed.get("title") or "").strip()
            or explicit_title
            or (ctx.title or "").strip()
            or combined_text.splitlines()[0][:80]
            or "Saved Recipe"
        ).strip()
        parsed["title"] = final_title
        md_text = _render_recipe_markdown(parsed)
        ingredients = [str(x).strip() for x in (parsed.get("ingredients") or []) if str(x).strip()]
        instructions = [str(x).strip() for x in (parsed.get("instructions") or []) if str(x).strip()]
        recipe_meta: dict[str, Any] = {
            "description": parsed.get("description"),
            "prep_time": parsed.get("prep_time"),
            "cook_time": parsed.get("cook_time"),
            "total_time": parsed.get("total_time"),
            "servings": parsed.get("servings"),
            "ingredients": ingredients,
            "instructions": instructions,
        }
        merged_tags = sorted(
            set(
                [
                    *(str(t).strip().lower() for t in (parsed.get("tags") or []) if str(t).strip()),
                    *(t.strip().lower() for t in (ctx.tags or []) if t.strip()),
                    "recipe",
                ]
            )
        )
    else:
        final_title = (
            explicit_title
            or (ctx.title or "").strip()
            or combined_text.splitlines()[0][:80]
            or (first_att_info["filename"] if first_att_info else "Saved Recipe")
        ).strip()
        md_text = combined_text
        ingredients = extract_ingredients_from_document({"raw_text": combined_text})
        recipe_meta = {"ingredients": ingredients}
        merged_tags = sorted(set([*(t.strip().lower() for t in (ctx.tags or []) if t.strip()), "recipe"]))

    s3_bucket: str | None = None
    s3_key: str | None = None
    mime_type = "text/markdown"
    source_type = "note"
    if first_att_info is not None:
        source_type = _source_type_for_recipe_attachment(first_att_info["filename"], first_att_info["mime"])
        if ctx.note_ingester is None and first_att_info["path"].is_file():
            storage = get_storage()
            if storage.enabled:
                try:
                    raw_hash = str(
                        first_att_info.get("content_hash")
                        or hashlib.sha256(first_att_info["path"].read_bytes()).hexdigest()
                    )
                    s3_bucket, s3_key = storage.upload_file_path(
                        first_att_info["path"],
                        first_att_info["filename"],
                        raw_hash,
                        content_type=first_att_info["mime"],
                    )
                    mime_type = first_att_info["mime"]
                except Exception:
                    logger.warning("Failed to archive original recipe file %s to BlobStore", first_att_info["filename"], exc_info=True)

    if ctx.note_ingester is not None:
        res = _invoke_note_ingester(
            ctx.note_ingester,
            NoteIngestRequest(
                title=final_title,
                text=md_text,
                doc_date=ctx.doc_date,
                ingested_by=ctx.owner_user,
                category="recipe",
                entities=list(ctx.entities or []),
                tags=merged_tags,
                metadata={**dict(ctx.note_metadata or {}), "recipe": recipe_meta},
                visibility=ctx.visibility,  # type: ignore[arg-type]
                domain="kitchen",  # type: ignore[arg-type]
                owner_user=ctx.owner_user,
                external_source=ctx.external_source,
                external_id=ctx.external_id,
                external_url=ctx.external_url,
            ),
            ctx.user_circles,
        )
    else:
        content_hash = hashlib.sha256(f"recipe_capture:{md_text}".encode("utf-8")).hexdigest()
        res = ingest_content(
            source_type=source_type,
            raw_text=md_text,
            content_hash=content_hash,
            title=final_title,
            doc_date=ctx.doc_date,
            ingested_by=ctx.owner_user,
            owner_user=ctx.owner_user,
            category="recipe",
            entities=list(ctx.entities or []),
            tags=merged_tags,
            metadata={**dict(ctx.note_metadata or {}), "recipe": recipe_meta},
            s3_bucket=s3_bucket,
            s3_key=s3_key,
            mime_type=mime_type,
            visibility=ctx.visibility,
            domain="kitchen",
            external_source=ctx.external_source,
            external_id=ctx.external_id,
            external_url=ctx.external_url,
            user_circles=ctx.user_circles,
        )

    doc_id = str(getattr(res, "document_id", "") or "") or None
    cap = _serialize_capture_result(
        res,
        fallback_title=final_title,
        fallback_category="recipe",
        domain="kitchen",
        filename=first_att_info["filename"] if first_att_info else None,
    )
    cap["title"] = getattr(res, "title", None) or final_title
    recipe_link = f"/kitchen?tab=recipes&recipe={doc_id}" if doc_id else "/kitchen?tab=recipes"
    ing_note = f" ({len(ingredients)} ingredient{'s' if len(ingredients) != 1 else ''})" if ingredients else ""
    summary_text = (
        f"Detected **Kitchen Recipe** — saved **{final_title}**{ing_note} into Kitchen Recipes.\n\n"
        f"[Open Recipes →]({recipe_link})"
    )

    return CaptureOutcome(
        domain="kitchen",
        visibility=ctx.visibility,
        document_id=doc_id,
        title=final_title,
        summary=summary_text[:240],
        category="recipe",
        chunks_created=int(getattr(res, "chunks_created", 0) or 0),
        events_created=int(getattr(res, "events_created", 0) or 0),
        attachments_queued=len(ctx.attachments),
        captures=[cap],
        chat_markdown=summary_text,
        chat_tool_calls=["smart_capture", "save_recipe"],
        chat_metadata={
            "domain": "kitchen",
            "smart_capture_status": "done",
            "captures": [cap],
        },
        thread_title=final_title,
        extra={
            "ingredients_count": len(ingredients),
            "structured_recipe": bool(parsed and (parsed.get("ingredients") or parsed.get("instructions"))),
        },
    )


KITCHEN_RECIPE_CAPTURE_SPEC = CaptureDomainSpec(
    domain="kitchen",
    label="Kitchen Recipe",
    description=(
        "A recipe card, cookbook page photo, recipe screenshot, or cooking instructions with "
        "an ingredients list and preparation steps."
    ),
    policy_domain="kitchen",
    default_category="recipe",
    classifier_rules=(
        "Cookbook pages, recipe cards, or cooking instructions with ingredients & directions -> `kitchen`.",
    ),
    handler=_handle_kitchen_recipe_capture,
    chat_cta_markdown="[Open Recipes →](/kitchen?tab=recipes)",
)


def register_capture_domain() -> None:
    """Register the `kitchen` recipe capture domain spec and structured handler."""
    if capture_domain_registry.get(KITCHEN_RECIPE_CAPTURE_SPEC.domain) is None:
        capture_domain_registry.register(KITCHEN_RECIPE_CAPTURE_SPEC)
    else:
        capture_domain_registry.register_handler(KITCHEN_RECIPE_CAPTURE_SPEC.domain, _handle_kitchen_recipe_capture)


register_capture_domain()
