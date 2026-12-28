import json
import logging
import re
from datetime import date
from typing import Any
from uuid import UUID

from pgvector import Vector
from psycopg.errors import UniqueViolation

from app.security import AccessScope
from app.db import get_conn
from app.embeddings import EmbeddingClient
from app.schemas import DiscoveredEntity, EntityCreate, EntityUpdate, PersonCreate
from app.services.household import normalize_circle, normalize_domain

logger = logging.getLogger(__name__)

# Generic one-word boilerplate names that should never auto-create durable directory stubs
_NOISY_ENTITY_NAMES: frozenset[str] = frozenset(
    {
        "store",
        "shop",
        "clinic",
        "doctor",
        "dentist",
        "hospital",
        "pharmacy",
        "company",
        "vendor",
        "provider",
        "contractor",
        "invoice",
        "receipt",
        "order",
        "payment",
        "bill",
        "statement",
        "policy",
        "insurance",
        "warranty",
        "account",
        "bank",
        "home",
        "house",
        "family",
        "household",
        "customer",
        "client",
        "service",
        "office",
        "support",
        "email",
        "unknown",
        "none",
        "n/a",
        "other",
        "general",
        "misc",
    }
)


def is_noisy_stub_entity(item: DiscoveredEntity) -> bool:
    """Return True if an auto-discovered entity looks like a low-value generic stub."""
    name = (item.canonical_name or "").strip()
    if len(name) < 3:
        return True
    norm = re.sub(r"[^a-z0-9\s]", " ", name.lower()).strip()
    if not norm or norm in _NOISY_ENTITY_NAMES:
        return True
    words = norm.split()
    if len(words) == 1 and words[0] in _NOISY_ENTITY_NAMES:
        return True
    # Pure numbers / order IDs / dates (e.g. "123456", "#88421")
    if all(w.isdigit() for w in words):
        return True
    return False


def build_entity_embedding_text(
    canonical_name: str,
    entity_type: str,
    aliases: list[str] | None = None,
    description: str | None = None,
    attributes: dict[str, Any] | None = None,
) -> str:
    parts = [f"{canonical_name} ({entity_type})"]
    if aliases:
        parts.append("Aliases: " + ", ".join(a for a in aliases if a.strip()))
    if description and description.strip():
        parts.append(description.strip())
    if attributes:
        attr_pairs = [
            f"{k}: {v}"
            for k, v in attributes.items()
            if v is not None and str(v).strip() != ""
        ]
        if attr_pairs:
            parts.append("Facts: " + "; ".join(attr_pairs))
    return " | ".join(parts)


def _embed_entity_text(text: str) -> tuple[Vector | None, str | None]:
    try:
        embedder = EmbeddingClient()
        vec = embedder.embed_documents([text])[0]
        return Vector(vec), embedder.model
    except Exception:
        logger.warning("Could not embed entity text; saving without embedding", exc_info=True)
        return None, None


def _clean_aliases(aliases: list[str] | None) -> list[str]:
    if not aliases:
        return []
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in aliases:
        val = item.strip()
        if val and val.lower() not in seen:
            seen.add(val.lower())
            cleaned.append(val)
    return cleaned


def list_entities(
    entity_type: str | None = None,
    is_core: bool | None = None,
    search: str | None = None,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    domain: str | None = "household",
    is_admin: bool = False,
) -> list[dict[str, Any]]:
    search_pattern = f"%{search.strip()}%" if search and search.strip() else None
    domain_filter = None if domain in (None, "", "all") else normalize_domain(domain, "household")
    scope = AccessScope.from_user(current_user, user_circles, is_admin=is_admin)
    allowed_circles = scope.shared_circles_for_domain(domain_filter)
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT
                id, entity_type, canonical_name, aliases, description,
                attributes, is_core,
                COALESCE(visibility, 'household') AS visibility,
                COALESCE(domain, 'household') AS domain,
                owner_user, created_at, updated_at
            FROM entities
            WHERE (
                  COALESCE(visibility, 'household') = ANY(%s::text[])
                  OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, '')) = lower(%s))
              )
              AND (%s::text IS NULL OR COALESCE(domain, 'household') = %s)
              AND (%s::text IS NULL OR entity_type = %s)
              AND (%s::boolean IS NULL OR is_core = %s)
              AND (
                  %s::text IS NULL
                  OR canonical_name ILIKE %s
                  OR COALESCE(description, '') ILIKE %s
                  OR EXISTS (SELECT 1 FROM unnest(aliases) AS a WHERE a ILIKE %s)
              )
            ORDER BY is_core DESC, entity_type ASC, canonical_name ASC
            """,
            (
                allowed_circles,
                current_user,
                current_user,
                domain_filter,
                domain_filter,
                entity_type,
                entity_type,
                is_core,
                is_core,
                search_pattern,
                search_pattern,
                search_pattern,
                search_pattern,
            ),
        ).fetchall()
    return [dict(r) for r in rows]


def list_core_entities(
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    domain: str | None = "household",
    is_admin: bool = False,
) -> list[dict[str, Any]]:
    return list_entities(
        is_core=True,
        current_user=current_user,
        user_circles=user_circles,
        domain=domain,
        is_admin=is_admin,
    )


def get_entity_by_id(
    entity_id: UUID | str,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    is_admin: bool = False,
    enforce_scope: bool = False,
) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT
                id, entity_type, canonical_name, aliases, description,
                attributes, is_core,
                COALESCE(visibility, 'household') AS visibility,
                COALESCE(domain, 'household') AS domain,
                owner_user, created_at, updated_at
            FROM entities
            WHERE id = %s::uuid
            """,
            (str(entity_id),),
        ).fetchone()
    if not row:
        return None
    ent = dict(row)
    if enforce_scope or current_user is not None or user_circles is not None:
        scope = AccessScope.from_user(current_user, user_circles, is_admin=is_admin)
        ent_vis = str(ent.get("visibility") or "household")
        ent_owner = ent.get("owner_user")
        if not scope.can_mutate_or_delete(ent_owner, ent_owner):
            domain_circles = scope.shared_circles_for_domain(ent.get("domain"))
            if ent_vis not in domain_circles:
                return None
    return ent


def resolve_entity_name(name: str | None) -> str | None:
    if not name or not name.strip():
        return None
    cleaned = name.strip()
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT canonical_name
            FROM entities
            WHERE lower(canonical_name) = lower(%s)
               OR EXISTS (
                   SELECT 1 FROM unnest(aliases) AS a WHERE lower(a) = lower(%s)
               )
            LIMIT 1
            """,
            (cleaned, cleaned),
        ).fetchone()
    return row["canonical_name"] if row else cleaned


def resolve_known_person(name: str | None) -> str | None:
    """Resolve `name` ONLY if it matches a registered person entity (ignores synthetic IDs like benchmark_100)."""
    if not name or not name.strip():
        return None
    cleaned = name.strip()
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT canonical_name
            FROM entities
            WHERE entity_type = 'person'
              AND (
                  lower(canonical_name) = lower(%s)
                  OR EXISTS (
                      SELECT 1 FROM unnest(aliases) AS a WHERE lower(a) = lower(%s)
                  )
              )
            LIMIT 1
            """,
            (cleaned, cleaned),
        ).fetchone()
    return row["canonical_name"] if row else None


DURABLE_AUTO_CREATE_TYPES = {"vehicle", "asset", "provider", "policy", "place"}


def _clean_attributes(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not raw:
        return {}
    cleaned: dict[str, Any] = {}
    for k, v in raw.items():
        key = str(k).strip()
        if not key or v is None:
            continue
        if isinstance(v, str):
            val = v.strip()
            if val and val.lower() not in ("null", "none", "n/a", "unknown"):
                cleaned[key] = val
        elif isinstance(v, (int, float, bool)):
            cleaned[key] = v
        else:
            val_str = str(v).strip()
            if val_str:
                cleaned[key] = val_str
    return cleaned


def _normalize_entity_phrase(text: str) -> str:
    s = text.lower().replace("&", " and ")
    s = re.sub(r"\bveterinary\b", "vet", s)
    s = re.sub(r"[^a-z0-9\s]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _find_matching_entity(
    conn: Any,
    canonical_name: str,
    entity_type: str,
    aliases: list[str],
    candidate_vec: Vector | None = None,
    *,
    domain: str = "household",
    visibility: str = "household",
) -> dict[str, Any] | None:
    norm_dom = normalize_domain(domain, "household")
    norm_vis = normalize_circle(visibility, "household")
    # 1. Exact canonical_name or alias match within the same domain & visibility scope
    candidates = [canonical_name, *aliases]
    for cand in candidates:
        row = conn.execute(
            """
            SELECT id, entity_type, canonical_name, aliases, description,
                   attributes, is_core,
                   COALESCE(visibility, 'household') AS visibility,
                   COALESCE(domain, 'household') AS domain,
                   owner_user, (embedding IS NOT NULL) AS has_embedding
            FROM entities
            WHERE COALESCE(domain, 'household') = %s
              AND COALESCE(visibility, 'household') = %s
              AND (
                  lower(canonical_name) = lower(%s)
                  OR EXISTS (SELECT 1 FROM unnest(aliases) AS a WHERE lower(a) = lower(%s))
              )
            LIMIT 1
            """,
            (norm_dom, norm_vis, cand, cand),
        ).fetchone()
        if row:
            return dict(row)

    # 2. Normalized & substring phrase match within the same entity_type, domain & visibility
    norm_cand = _normalize_entity_phrase(canonical_name)
    same_type_rows = conn.execute(
        """
        SELECT id, entity_type, canonical_name, aliases, description,
               attributes, is_core,
               COALESCE(visibility, 'household') AS visibility,
               COALESCE(domain, 'household') AS domain,
               owner_user, (embedding IS NOT NULL) AS has_embedding
        FROM entities
        WHERE entity_type = %s
          AND COALESCE(domain, 'household') = %s
          AND COALESCE(visibility, 'household') = %s
        """,
        (entity_type, norm_dom, norm_vis),
    ).fetchall()

    for r in same_type_rows:
        norm_existing = _normalize_entity_phrase(r["canonical_name"])
        if norm_cand and norm_cand == norm_existing:
            return dict(r)
        for alias in r["aliases"] or []:
            if norm_cand and norm_cand == _normalize_entity_phrase(alias):
                return dict(r)

        shorter, longer = (
            (norm_cand, norm_existing)
            if len(norm_cand) <= len(norm_existing)
            else (norm_existing, norm_cand)
        )
        if len(shorter) >= 6 and (" " in shorter) and shorter in longer:
            return dict(r)
        # Single-word vehicle make (e.g. "Subaru") matches existing "Subaru Outback" when unique
        if entity_type == "vehicle" and len(shorter) >= 5 and " " not in shorter:
            if shorter in longer.split():
                return dict(r)

    # 3. High-confidence vector cosine similarity within the same entity_type, domain & visibility
    if candidate_vec is not None and entity_type in DURABLE_AUTO_CREATE_TYPES:
        max_dist = 0.08 if entity_type == "vehicle" else 0.14
        sim_row = conn.execute(
            """
            SELECT id, entity_type, canonical_name, aliases, description,
                   attributes, is_core,
                   COALESCE(visibility, 'household') AS visibility,
                   COALESCE(domain, 'household') AS domain,
                   owner_user, (embedding IS NOT NULL) AS has_embedding,
                   (embedding <=> %s) AS dist
            FROM entities
            WHERE entity_type = %s
              AND COALESCE(domain, 'household') = %s
              AND COALESCE(visibility, 'household') = %s
              AND embedding IS NOT NULL
              AND (embedding <=> %s) <= %s
            ORDER BY embedding <=> %s ASC
            LIMIT 1
            """,
            (candidate_vec, entity_type, norm_dom, norm_vis, candidate_vec, max_dist, candidate_vec),
        ).fetchone()
        if sim_row:
            return dict(sim_row)

    return None


def merge_entities(source_id: UUID | str, target_id: UUID | str) -> dict[str, Any] | None:
    """Merge `source_id` into `target_id`: union aliases & attributes, rewrite doc/event refs, delete source."""
    if str(source_id) == str(target_id):
        raise ValueError("Source and target entities must be different")

    source = get_entity_by_id(source_id)
    target = get_entity_by_id(target_id)
    if not source or not target:
        return None

    target_name = target["canonical_name"]
    source_name = source["canonical_name"]

    merged_aliases = _clean_aliases(
        [
            a
            for a in (
                [*(target.get("aliases") or []), source_name, *(source.get("aliases") or [])]
            )
            if a.strip().lower() != target_name.lower()
        ]
    )
    merged_attrs = {**(source.get("attributes") or {}), **(target.get("attributes") or {})}
    merged_desc = target.get("description") or source.get("description")
    merged_is_core = bool(target.get("is_core") or source.get("is_core"))

    embed_text = build_entity_embedding_text(
        canonical_name=target_name,
        entity_type=target["entity_type"],
        aliases=merged_aliases,
        description=merged_desc,
        attributes=merged_attrs,
    )
    vec, embed_model = _embed_entity_text(embed_text)

    with get_conn() as conn:
        row = conn.execute(
            """
            UPDATE entities
            SET aliases = %s,
                description = %s,
                attributes = %s::jsonb,
                is_core = %s,
                embedding = COALESCE(%s, embedding),
                embedding_model = COALESCE(%s, embedding_model)
            WHERE id = %s::uuid
            RETURNING id, entity_type, canonical_name, aliases, description,
                      attributes, is_core, created_at, updated_at
            """,
            (
                merged_aliases,
                merged_desc,
                json.dumps(merged_attrs),
                merged_is_core,
                vec,
                embed_model,
                str(target_id),
            ),
        ).fetchone()

        # Rewrite references in documents and events from source_name -> target_name (deduped)
        for table, col in (
            ("documents", "entities"),
            ("documents", "people"),
            ("events", "entities"),
            ("events", "people"),
        ):
            conn.execute(
                f"""
                UPDATE {table}
                SET {col} = (
                    SELECT ARRAY(
                        SELECT DISTINCT CASE WHEN lower(x) = lower(%s) THEN %s ELSE x END
                        FROM unnest({col}) AS x
                    )
                )
                WHERE EXISTS (SELECT 1 FROM unnest({col}) AS x WHERE lower(x) = lower(%s))
                """,
                (source_name, target_name, source_name),
            )

        conn.execute("DELETE FROM entities WHERE id = %s::uuid", (str(source_id),))
        conn.execute("DELETE FROM people WHERE id = %s::uuid", (str(source_id),))
        conn.commit()

    return dict(row) if row else None


def upsert_derived_entities(
    discovered: list[DiscoveredEntity],
    *,
    visibility: str = "household",
    domain: str = "household",
    owner_user: str | None = None,
) -> list[dict[str, Any]]:
    """Smartly merge or create durable scoped entities derived from ingested notes/files."""
    if not discovered:
        return []

    norm_vis = normalize_circle(visibility, "household")
    norm_dom = normalize_domain(domain, "household")
    results: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for item in discovered:
        name = item.canonical_name.strip()
        if not name or is_noisy_stub_entity(item):
            continue
        aliases = _clean_aliases([a for a in item.aliases if a.strip().lower() != name.lower()])
        attrs = _clean_attributes(item.attributes)
        desc = item.description.strip() if item.description and item.description.strip() else None

        embed_text_initial = build_entity_embedding_text(
            canonical_name=name,
            entity_type=item.entity_type,
            aliases=aliases,
            description=desc,
            attributes=attrs,
        )
        initial_vec, initial_model = (
            _embed_entity_text(embed_text_initial)
            if item.entity_type in DURABLE_AUTO_CREATE_TYPES
            else (None, None)
        )

        with get_conn() as conn:
            existing = _find_matching_entity(
                conn,
                name,
                item.entity_type,
                aliases,
                candidate_vec=initial_vec,
                domain=norm_dom,
                visibility=norm_vis,
            )

        if existing:
            ent_id = str(existing["id"])
            if ent_id in seen_ids:
                continue

            old_name = existing["canonical_name"]
            # Keep existing canonical_name; fold incoming name into aliases if different
            extra_aliases = [name] if name.lower() != old_name.lower() else []
            merged_aliases = _clean_aliases(
                [
                    a
                    for a in ([*(existing.get("aliases") or []), *aliases, *extra_aliases])
                    if a.strip().lower() != old_name.lower()
                ]
            )
            old_attrs = dict(existing.get("attributes") or {})
            merged_attrs = {**old_attrs, **attrs}
            merged_desc = existing.get("description") or desc

            changed = (
                merged_aliases != (existing.get("aliases") or [])
                or merged_attrs != old_attrs
                or merged_desc != existing.get("description")
                or not existing.get("has_embedding")
            )

            if not changed:
                seen_ids.add(ent_id)
                continue

            # Compute embedding OUTSIDE any open DB connection to prevent pool starvation
            embed_text = build_entity_embedding_text(
                canonical_name=old_name,
                entity_type=existing["entity_type"],
                aliases=merged_aliases,
                description=merged_desc,
                attributes=merged_attrs,
            )
            vec, embed_model = _embed_entity_text(embed_text)

            with get_conn() as conn:
                row = conn.execute(
                    """
                    UPDATE entities
                    SET aliases = %s,
                        description = %s,
                        attributes = %s::jsonb,
                        embedding = COALESCE(%s, embedding),
                        embedding_model = COALESCE(%s, embedding_model)
                    WHERE id = %s::uuid
                    RETURNING id, entity_type, canonical_name, aliases, description,
                              attributes, is_core,
                              COALESCE(visibility, 'household') AS visibility,
                              COALESCE(domain, 'household') AS domain,
                              owner_user, created_at, updated_at
                    """,
                    (
                        merged_aliases,
                        merged_desc,
                        json.dumps(merged_attrs),
                        vec,
                        embed_model,
                        ent_id,
                    ),
                ).fetchone()
                conn.commit()
            if row:
                seen_ids.add(ent_id)
                results.append({**dict(row), "action": "updated"})
            continue

        # Guardrail: only auto-create durable household types (never random strangers or vague concepts)
        if item.entity_type not in DURABLE_AUTO_CREATE_TYPES:
            continue

        vec, embed_model = initial_vec, initial_model

        with get_conn() as conn:
            try:
                row = conn.execute(
                    """
                    INSERT INTO entities (
                        entity_type, canonical_name, aliases, description,
                        attributes, is_core, visibility, domain, owner_user,
                        embedding, embedding_model
                    )
                    VALUES (%s, %s, %s, %s, %s::jsonb, false, %s, %s, %s, %s, %s)
                    RETURNING id, entity_type, canonical_name, aliases, description,
                              attributes, is_core,
                              COALESCE(visibility, 'household') AS visibility,
                              COALESCE(domain, 'household') AS domain,
                              owner_user, created_at, updated_at
                    """,
                    (
                        item.entity_type,
                        name,
                        aliases,
                        desc,
                        json.dumps(attrs),
                        norm_vis,
                        norm_dom,
                        owner_user,
                        vec,
                        embed_model,
                    ),
                ).fetchone()
                conn.commit()
                if row:
                    ent_id = str(row["id"])
                    seen_ids.add(ent_id)
                    results.append({**dict(row), "action": "created"})
            except UniqueViolation:
                conn.rollback()
                logger.debug("Concurrent insert race for entity '%s'; skipping", name)

    return results


def create_entity(payload: EntityCreate, *, owner_user: str | None = None) -> dict[str, Any]:
    canonical_name = payload.canonical_name.strip()
    aliases = _clean_aliases(payload.aliases)
    norm_vis = normalize_circle(getattr(payload, "visibility", "household"), "household")
    norm_dom = normalize_domain(getattr(payload, "domain", "household"), "household")
    embed_text = build_entity_embedding_text(
        canonical_name=canonical_name,
        entity_type=payload.entity_type,
        aliases=aliases,
        description=payload.description,
        attributes=payload.attributes,
    )
    vec, embed_model = _embed_entity_text(embed_text)

    with get_conn() as conn:
        try:
            row = conn.execute(
                """
                INSERT INTO entities (
                    entity_type, canonical_name, aliases, description,
                    attributes, is_core, visibility, domain, owner_user,
                    embedding, embedding_model
                )
                VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s)
                RETURNING
                    id, entity_type, canonical_name, aliases, description,
                    attributes, is_core,
                    COALESCE(visibility, 'household') AS visibility,
                    COALESCE(domain, 'household') AS domain,
                    owner_user, created_at, updated_at
                """,
                (
                    payload.entity_type,
                    canonical_name,
                    aliases,
                    payload.description,
                    json.dumps(payload.attributes or {}),
                    payload.is_core,
                    norm_vis,
                    norm_dom,
                    owner_user,
                    vec,
                    embed_model,
                ),
            ).fetchone()
            conn.commit()
        except UniqueViolation as exc:
            conn.rollback()
            raise ValueError(f"Entity '{canonical_name}' already exists") from exc
    return dict(row)


def update_entity(entity_id: UUID | str, payload: EntityUpdate) -> dict[str, Any] | None:
    existing = get_entity_by_id(entity_id)
    if not existing:
        return None

    updates = payload.model_dump(exclude_unset=True)
    entity_type = updates.get("entity_type", existing["entity_type"])
    canonical_name = (updates.get("canonical_name") or existing["canonical_name"]).strip()
    aliases = _clean_aliases(updates["aliases"]) if "aliases" in updates and updates["aliases"] is not None else existing["aliases"]
    description = updates["description"] if "description" in updates else existing["description"]
    attributes = updates["attributes"] if "attributes" in updates and updates["attributes"] is not None else existing["attributes"]
    is_core = updates["is_core"] if "is_core" in updates and updates["is_core"] is not None else existing["is_core"]

    embed_text = build_entity_embedding_text(
        canonical_name=canonical_name,
        entity_type=entity_type,
        aliases=aliases,
        description=description,
        attributes=attributes,
    )
    vec, embed_model = _embed_entity_text(embed_text)

    with get_conn() as conn:
        try:
            row = conn.execute(
                """
                UPDATE entities
                SET entity_type = %s,
                    canonical_name = %s,
                    aliases = %s,
                    description = %s,
                    attributes = %s::jsonb,
                    is_core = %s,
                    embedding = COALESCE(%s, embedding),
                    embedding_model = COALESCE(%s, embedding_model)
                WHERE id = %s::uuid
                RETURNING
                    id, entity_type, canonical_name, aliases, description,
                    attributes, is_core, created_at, updated_at
                """,
                (
                    entity_type,
                    canonical_name,
                    aliases,
                    description,
                    json.dumps(attributes or {}),
                    is_core,
                    vec,
                    embed_model,
                    str(entity_id),
                ),
            ).fetchone()
            conn.commit()
        except UniqueViolation as exc:
            conn.rollback()
            raise ValueError(f"Entity '{canonical_name}' already exists") from exc
    return dict(row) if row else None


def delete_entity(entity_id: UUID | str) -> bool:
    with get_conn() as conn:
        deleted = conn.execute(
            "DELETE FROM entities WHERE id = %s::uuid RETURNING id",
            (str(entity_id),),
        ).fetchone()
        if deleted:
            conn.execute("DELETE FROM people WHERE id = %s::uuid", (str(entity_id),))
        conn.commit()
    return deleted is not None


def upsert_person_compat(payload: PersonCreate) -> dict[str, Any]:
    """Compatibility writer for POST /people that syncs both `entities` and `people`."""
    canonical_name = payload.canonical_name.strip()
    aliases = _clean_aliases(payload.aliases)
    entity_type = "pet" if (payload.relationship or "").strip().lower() == "pet" else "person"

    attrs: dict[str, Any] = {}
    if payload.birth_date is not None:
        attrs["birth_date"] = payload.birth_date.isoformat()
    if payload.notes:
        attrs["notes"] = payload.notes
    if payload.relationship:
        attrs["relationship"] = payload.relationship

    embed_text = build_entity_embedding_text(
        canonical_name=canonical_name,
        entity_type=entity_type,
        aliases=aliases,
        description=payload.relationship,
        attributes=attrs,
    )
    vec, embed_model = _embed_entity_text(embed_text)

    with get_conn() as conn:
        entity_row = conn.execute(
            """
            INSERT INTO entities (
                entity_type, canonical_name, aliases, description,
                attributes, is_core, embedding, embedding_model
            )
            VALUES (%s, %s, %s, %s, %s::jsonb, true, %s, %s)
            ON CONFLICT (canonical_name) DO UPDATE SET
                entity_type = EXCLUDED.entity_type,
                aliases = EXCLUDED.aliases,
                description = COALESCE(EXCLUDED.description, entities.description),
                attributes = entities.attributes || EXCLUDED.attributes,
                is_core = true,
                embedding = COALESCE(EXCLUDED.embedding, entities.embedding),
                embedding_model = COALESCE(EXCLUDED.embedding_model, entities.embedding_model)
            RETURNING id, canonical_name, aliases, description, attributes, created_at, updated_at
            """,
            (
                entity_type,
                canonical_name,
                aliases,
                payload.relationship,
                json.dumps(attrs),
                vec,
                embed_model,
            ),
        ).fetchone()

        conn.execute(
            """
            INSERT INTO people (id, canonical_name, aliases, relationship, birth_date, notes)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (canonical_name) DO UPDATE SET
                aliases = EXCLUDED.aliases,
                relationship = COALESCE(EXCLUDED.relationship, people.relationship),
                birth_date = COALESCE(EXCLUDED.birth_date, people.birth_date),
                notes = COALESCE(EXCLUDED.notes, people.notes)
            """,
            (
                entity_row["id"],
                canonical_name,
                aliases,
                payload.relationship,
                payload.birth_date,
                payload.notes,
            ),
        )
        conn.commit()

    return entity_to_person_out(dict(entity_row))


def entity_to_person_out(row: dict[str, Any]) -> dict[str, Any]:
    attrs = row.get("attributes") or {}
    raw_birth = attrs.get("birth_date")
    parsed_birth: date | None = None
    if isinstance(raw_birth, date):
        parsed_birth = raw_birth
    elif isinstance(raw_birth, str) and raw_birth.strip():
        try:
            parsed_birth = date.fromisoformat(raw_birth.strip()[:10])
        except ValueError:
            parsed_birth = None

    return {
        "id": row["id"],
        "canonical_name": row["canonical_name"],
        "aliases": row.get("aliases") or [],
        "relationship": attrs.get("relationship") or row.get("description"),
        "birth_date": parsed_birth,
        "notes": attrs.get("notes"),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def lookup_entity(
    query: str = "",
    entity_type: str | None = None,
    limit: int = 10,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    domain: str | None = "household",
    is_admin: bool = False,
) -> list[dict[str, Any]]:
    cleaned = (query or "").strip()
    if not cleaned and not entity_type:
        return []

    domain_filter = None if domain in (None, "", "all") else normalize_domain(domain, "household")
    scope = AccessScope.from_user(current_user, user_circles, is_admin=is_admin)
    allowed_circles = scope.shared_circles_for_domain(domain_filter)

    if not cleaned and entity_type:
        with get_conn() as conn:
            rows = conn.execute(
                """
                SELECT
                    id,
                    entity_type,
                    canonical_name,
                    aliases,
                    description,
                    attributes,
                    is_core,
                    COALESCE(visibility, 'household') AS visibility,
                    COALESCE(domain, 'household') AS domain,
                    1.0::numeric AS score
                FROM entities
                WHERE entity_type = %s
                  AND (
                      COALESCE(visibility, 'household') = ANY(%s::text[])
                      OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, '')) = lower(%s))
                  )
                  AND (%s::text IS NULL OR COALESCE(domain, 'household') = %s)
                ORDER BY is_core DESC, canonical_name ASC
                LIMIT %s
                """,
                (entity_type, allowed_circles, current_user, current_user, domain_filter, domain_filter, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    q_vec: Vector | None = None
    try:
        embedder = EmbeddingClient()
        q_vec = Vector(embedder.embed_query(cleaned))
    except Exception:
        logger.warning("Embedding lookup_entity query failed; using lexical/trigram matching", exc_info=True)

    like_pattern = f"%{cleaned}%"

    with get_conn() as conn:
        rows = conn.execute(
            """
            WITH scored AS (
                SELECT
                    id,
                    entity_type,
                    canonical_name,
                    aliases,
                    description,
                    attributes,
                    is_core,
                    COALESCE(visibility, 'household') AS visibility,
                    COALESCE(domain, 'household') AS domain,
                    CASE
                        WHEN lower(canonical_name) = lower(%s)
                          OR EXISTS (SELECT 1 FROM unnest(aliases) AS a WHERE lower(a) = lower(%s))
                        THEN 1.0::double precision
                        WHEN canonical_name ILIKE %s
                          OR EXISTS (SELECT 1 FROM unnest(aliases) AS a WHERE a ILIKE %s)
                        THEN 0.85::double precision
                        WHEN COALESCE(description, '') ILIKE %s
                          OR attributes::text ILIKE %s
                        THEN 0.72::double precision
                        ELSE 0.0::double precision
                    END AS lexical_score,
                    similarity(canonical_name, %s)::double precision AS trgm_score,
                    CASE
                        WHEN %s::vector IS NOT NULL AND embedding IS NOT NULL
                        THEN (1.0 - (embedding <=> %s::vector))::double precision
                        ELSE 0.0::double precision
                    END AS vector_score
                FROM entities
                WHERE (%s::text IS NULL OR entity_type = %s)
                  AND (
                      COALESCE(visibility, 'household') = ANY(%s::text[])
                      OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, '')) = lower(%s))
                  )
                  AND (%s::text IS NULL OR COALESCE(domain, 'household') = %s)
            )
            SELECT
                id,
                entity_type,
                canonical_name,
                aliases,
                description,
                attributes,
                is_core,
                visibility,
                domain,
                round(GREATEST(lexical_score, trgm_score, vector_score)::numeric, 4) AS score
            FROM scored
            WHERE %s::text IS NOT NULL
               OR lexical_score > 0
               OR trgm_score >= 0.25
               OR vector_score >= 0.45
            ORDER BY GREATEST(lexical_score, trgm_score, vector_score) DESC, is_core DESC, canonical_name ASC
            LIMIT %s
            """,
            (
                cleaned,
                cleaned,
                like_pattern,
                like_pattern,
                like_pattern,
                like_pattern,
                cleaned,
                q_vec,
                q_vec,
                entity_type,
                entity_type,
                allowed_circles,
                current_user,
                current_user,
                domain_filter,
                domain_filter,
                entity_type,
                limit,
            ),
        ).fetchall()

    return [dict(r) for r in rows]
