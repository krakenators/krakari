import logging
import re
from datetime import date
from typing import Any
from uuid import UUID

from pgvector import Vector

from app.db import get_conn
from app.embeddings import get_embedding_client
from app.observability import record_embedder_fallback
from app.security import AccessScope
from app.services.entities import entity_to_person_out, resolve_entity_name

logger = logging.getLogger(__name__)

_FIRST_PERSON_QUERY_RE = re.compile(
    r"\b("
    r"my|mine|myself"
    r"|(?:for|about|to|with)\s+me"
    r"|(?:did|do|am|was|have|had|can|could|should|will|would)\s+i"
    r"|i(?:'m|'ve|'d|'ll|\s+(?:have|had|am|was|went|saw|paid|pay|booked|got|own|scheduled|need|bought|visited|took))"
    r")\b",
    re.IGNORECASE,
)


def has_first_person_intent(query: str) -> bool:
    """Return True when the user asks a first-person question (e.g. 'my doctor', 'my car', 'my flight')."""
    return bool(_FIRST_PERSON_QUERY_RE.search(query or ""))


def apply_first_person_boost(
    items: list[dict[str, Any]],
    *,
    query: str,
    current_user: str | None,
    score_key: str = "rrf_score",
) -> list[dict[str, Any]]:
    """Boost records referencing or owned by `current_user` when the query uses first-person phrasing."""
    if not items or not current_user or not has_first_person_intent(query):
        return items
    user_lower = current_user.strip().lower()
    if not user_lower:
        return items

    def _affinity(row: dict[str, Any]) -> float:
        boost = 0.0
        people = [str(p).strip().lower() for p in (row.get("people") or [])]
        entities = [str(e).strip().lower() for e in (row.get("entities") or [])]
        owner = str(row.get("owner_user") or "").strip().lower()
        vis = str(row.get("visibility") or "").strip().lower()
        if user_lower in people or user_lower in entities:
            boost += 0.35
        if owner == user_lower:
            boost += 0.25 if vis == "private" else 0.12
        return boost

    def _sort_key(pair: tuple[int, dict[str, Any]]) -> tuple[float, int]:
        idx, row = pair
        base = row.get(score_key)
        base_f = float(base) if base is not None else max(0.0, 1.0 - idx * 0.05)
        aff = _affinity(row)
        return (base_f * (1.0 + aff) + (aff * 0.05), -idx)

    ranked = sorted(enumerate(items), key=_sort_key, reverse=True)
    return [row for _, row in ranked]


def _enable_hnsw_iterative_scan(conn: Any) -> None:
    """Enable pgvector 0.8+ iterative HNSW scan inside the current transaction so filtered searches keep full recall."""
    try:
        conn.execute("SAVEPOINT sp_hnsw_scan")
        conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
        conn.execute("RELEASE SAVEPOINT sp_hnsw_scan")
    except Exception:
        try:
            conn.execute("ROLLBACK TO SAVEPOINT sp_hnsw_scan")
            conn.execute("RELEASE SAVEPOINT sp_hnsw_scan")
        except Exception:
            pass


def _try_embed_query(query: str) -> Vector | None:
    """Embed a search query; returns None on embedder outage so search degrades gracefully to FTS/trigram."""
    try:
        return Vector(get_embedding_client().embed_query(query))
    except Exception:
        record_embedder_fallback()
        logger.warning("Embedding service unavailable; falling back to keyword/FTS search", exc_info=True)
        return None


def list_people() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, entity_type, canonical_name, aliases, description, attributes, created_at, updated_at
            FROM entities
            WHERE entity_type IN ('person', 'pet')
            ORDER BY canonical_name ASC
            """
        ).fetchall()
    return [entity_to_person_out(dict(r)) for r in rows]


def resolve_person_name(name: str | None) -> str | None:
    return resolve_entity_name(name)


def query_events(
    query: str,
    person: str | None = None,
    entity: str | None = None,
    category: str | None = None,
    date_from: date | str | None = None,
    date_to: date | str | None = None,
    limit: int = 8,
    max_cosine_distance: float = 0.48,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    domain: str | None = "household",
    is_admin: bool = False,
    include_superseded: bool = False,
) -> list[dict[str, Any]]:
    q_vec = _try_embed_query(query)
    canonical_filter = resolve_entity_name(entity or person)
    domain_filter = None if domain in (None, "", "all") else domain.strip().lower()
    scope = AccessScope.from_user(current_user, user_circles, is_admin=is_admin)
    allowed_circles = scope.shared_circles_for_domain(domain_filter)

    with get_conn() as conn:
        if q_vec is not None:
            _enable_hnsw_iterative_scan(conn)
            rows = conn.execute(
                """
                SELECT
                    e.id,
                    e.document_id,
                    e.event_date,
                    e.date_precision,
                    e.people,
                    e.entities,
                    e.category,
                    e.title,
                    e.provider_or_location,
                    e.details,
                    d.title AS document_title,
                    d.source_type,
                    d.s3_bucket,
                    d.s3_key,
                    COALESCE(d.visibility, 'household') AS visibility,
                    COALESCE(d.domain, 'household') AS domain,
                    d.owner_user,
                    CASE
                        WHEN e.embedding IS NOT NULL THEN round((1 - (e.embedding <=> %s))::numeric, 4)
                        ELSE NULL
                    END AS similarity
                FROM events e
                LEFT JOIN documents d ON d.id = e.document_id
                WHERE (
                      d.id IS NULL
                      OR d.visibility = ANY(%s::text[])
                      OR (%s::text IS NOT NULL AND lower(COALESCE(d.owner_user, d.ingested_by, '')) = lower(%s))
                  )
                  AND (d.id IS NULL OR %s::text IS NULL OR COALESCE(d.domain, 'household') = %s)
                  AND (
                      %s::boolean
                      OR d.id IS NULL
                      OR NOT EXISTS (
                          SELECT 1 FROM documents sup
                          WHERE sup.supersedes_document_id = d.id
                            AND sup.status = 'processed'
                            AND COALESCE(sup.domain, 'household') = COALESCE(d.domain, 'household')
                            AND (
                                sup.visibility = ANY(%s::text[])
                                OR (%s::text IS NOT NULL AND lower(COALESCE(sup.owner_user, sup.ingested_by, '')) = lower(%s))
                            )
                      )
                  )
                  AND (
                      %s::text IS NULL
                      OR EXISTS (SELECT 1 FROM unnest(e.people) AS p WHERE lower(p) = lower(%s))
                      OR EXISTS (SELECT 1 FROM unnest(e.entities) AS ent WHERE lower(ent) = lower(%s))
                  )
                  AND (%s::text IS NULL OR lower(e.category) = lower(%s))
                  AND (%s::date IS NULL OR e.event_date >= %s::date)
                  AND (%s::date IS NULL OR e.event_date <= %s::date)
                  AND (
                      %s::text IS NOT NULL
                      OR (e.embedding IS NOT NULL AND (e.embedding <=> %s) <= %s)
                      OR e.title %% %s
                      OR COALESCE(e.provider_or_location, '') %% %s
                  )
                ORDER BY e.event_date DESC, similarity DESC NULLS LAST
                LIMIT %s
                """,
                (
                    q_vec,
                    allowed_circles,
                    current_user,
                    current_user,
                    domain_filter,
                    domain_filter,
                    include_superseded,
                    allowed_circles,
                    current_user,
                    current_user,
                    canonical_filter,
                    canonical_filter,
                    canonical_filter,
                    category,
                    category,
                    date_from,
                    date_from,
                    date_to,
                    date_to,
                    category,
                    q_vec,
                    max_cosine_distance,
                    query,
                    query,
                    limit,
                ),
            ).fetchall()
        else:
            # Graceful keyword/trigram fallback when embedder is offline
            like_pat = f"%{query.strip()}%"
            rows = conn.execute(
                """
                SELECT
                    e.id,
                    e.document_id,
                    e.event_date,
                    e.date_precision,
                    e.people,
                    e.entities,
                    e.category,
                    e.title,
                    e.provider_or_location,
                    e.details,
                    d.title AS document_title,
                    d.source_type,
                    d.s3_bucket,
                    d.s3_key,
                    COALESCE(d.visibility, 'household') AS visibility,
                    COALESCE(d.domain, 'household') AS domain,
                    d.owner_user,
                    NULL::numeric AS similarity
                FROM events e
                LEFT JOIN documents d ON d.id = e.document_id
                WHERE (
                      d.id IS NULL
                      OR d.visibility = ANY(%s::text[])
                      OR (%s::text IS NOT NULL AND lower(COALESCE(d.owner_user, d.ingested_by, '')) = lower(%s))
                  )
                  AND (d.id IS NULL OR %s::text IS NULL OR COALESCE(d.domain, 'household') = %s)
                  AND (
                      %s::boolean
                      OR d.id IS NULL
                      OR NOT EXISTS (
                          SELECT 1 FROM documents sup
                          WHERE sup.supersedes_document_id = d.id
                            AND sup.status = 'processed'
                            AND COALESCE(sup.domain, 'household') = COALESCE(d.domain, 'household')
                            AND (
                                sup.visibility = ANY(%s::text[])
                                OR (%s::text IS NOT NULL AND lower(COALESCE(sup.owner_user, sup.ingested_by, '')) = lower(%s))
                            )
                      )
                  )
                  AND (
                      %s::text IS NULL
                      OR EXISTS (SELECT 1 FROM unnest(e.people) AS p WHERE lower(p) = lower(%s))
                      OR EXISTS (SELECT 1 FROM unnest(e.entities) AS ent WHERE lower(ent) = lower(%s))
                  )
                  AND (%s::text IS NULL OR lower(e.category) = lower(%s))
                  AND (%s::date IS NULL OR e.event_date >= %s::date)
                  AND (%s::date IS NULL OR e.event_date <= %s::date)
                  AND (
                      %s::text IS NOT NULL
                      OR e.title %% %s
                      OR COALESCE(e.provider_or_location, '') %% %s
                      OR e.title ILIKE %s
                      OR COALESCE(e.details, '') ILIKE %s
                  )
                ORDER BY e.event_date DESC
                LIMIT %s
                """,
                (
                    allowed_circles,
                    current_user,
                    current_user,
                    domain_filter,
                    domain_filter,
                    include_superseded,
                    allowed_circles,
                    current_user,
                    current_user,
                    canonical_filter,
                    canonical_filter,
                    canonical_filter,
                    category,
                    category,
                    date_from,
                    date_from,
                    date_to,
                    date_to,
                    category,
                    query,
                    query,
                    like_pat,
                    like_pat,
                    limit,
                ),
            ).fetchall()

    return apply_first_person_boost(
        [dict(r) for r in rows],
        query=query,
        current_user=current_user,
        score_key="similarity",
    )


def hybrid_search(
    query: str,
    person: str | None = None,
    entity: str | None = None,
    category: str | None = None,
    date_from: date | str | None = None,
    date_to: date | str | None = None,
    limit: int = 8,
    min_cosine_sim: float = 0.52,
    relative_dropoff: float = 0.14,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    domain: str | None = "household",
    is_admin: bool = False,
    include_superseded: bool = False,
) -> list[dict[str, Any]]:
    q_vec = _try_embed_query(query)
    canonical_filter = resolve_entity_name(entity or person)
    max_cosine_dist = max(0.0, 1.0 - min_cosine_sim)
    domain_filter = None if domain in (None, "", "all") else domain.strip().lower()
    scope = AccessScope.from_user(current_user, user_circles, is_admin=is_admin)
    allowed_circles = scope.shared_circles_for_domain(domain_filter)

    with get_conn() as conn:
        if q_vec is None:
            # FTS-only fallback so search keeps working even if Ollama / embedder is restarting
            rows = conn.execute(
                """
                SELECT
                    d.id AS document_id,
                    d.title,
                    d.doc_date,
                    d.ingested_at,
                    d.source_type,
                    d.category,
                    d.people,
                    d.entities,
                    d.tags,
                    d.s3_bucket,
                    d.s3_key,
                    d.visibility,
                    COALESCE(d.domain, 'household') AS domain,
                    d.owner_user,
                    c.chunk_index,
                    c.content,
                    round(ts_rank_cd(c.tsv, websearch_to_tsquery('english', %s))::numeric, 6) AS rrf_score,
                    true AS keyword_match,
                    NULL::numeric AS cosine_similarity
                FROM chunks c
                JOIN documents d ON d.id = c.document_id
                WHERE c.tsv @@ websearch_to_tsquery('english', %s)
                  AND (
                      d.visibility = ANY(%s::text[])
                      OR (%s::text IS NOT NULL AND lower(COALESCE(d.owner_user, d.ingested_by, '')) = lower(%s))
                  )
                  AND (%s::text IS NULL OR COALESCE(d.domain, 'household') = %s)
                  AND (
                      %s::boolean
                      OR NOT EXISTS (
                          SELECT 1 FROM documents sup
                          WHERE sup.supersedes_document_id = d.id
                            AND sup.status = 'processed'
                            AND COALESCE(sup.domain, 'household') = COALESCE(d.domain, 'household')
                            AND (
                                sup.visibility = ANY(%s::text[])
                                OR (%s::text IS NOT NULL AND lower(COALESCE(sup.owner_user, sup.ingested_by, '')) = lower(%s))
                            )
                      )
                  )
                  AND (
                      %s::text IS NULL
                      OR EXISTS (SELECT 1 FROM unnest(d.people) AS p WHERE lower(p) = lower(%s))
                      OR EXISTS (SELECT 1 FROM unnest(d.entities) AS ent WHERE lower(ent) = lower(%s))
                  )
                  AND (%s::text IS NULL OR lower(d.category) = lower(%s))
                  AND (%s::date IS NULL OR COALESCE(d.doc_date::date, d.ingested_at::date) >= %s::date)
                  AND (%s::date IS NULL OR COALESCE(d.doc_date::date, d.ingested_at::date) <= %s::date)
                ORDER BY rrf_score DESC
                LIMIT %s
                """,
                (
                    query,
                    query,
                    allowed_circles,
                    current_user,
                    current_user,
                    domain_filter,
                    domain_filter,
                    include_superseded,
                    allowed_circles,
                    current_user,
                    current_user,
                    canonical_filter,
                    canonical_filter,
                    canonical_filter,
                    category,
                    category,
                    date_from,
                    date_from,
                    date_to,
                    date_to,
                    limit,
                ),
            ).fetchall()
            return apply_first_person_boost(
                [dict(r) for r in rows],
                query=query,
                current_user=current_user,
                score_key="rrf_score",
            )

        _enable_hnsw_iterative_scan(conn)
        rows = conn.execute(
            """
            WITH semantic AS (
                SELECT
                    c.id,
                    ROW_NUMBER() OVER (ORDER BY c.embedding <=> %s) AS rank,
                    1 - (c.embedding <=> %s) AS cosine_sim
                FROM chunks c
                JOIN documents d ON d.id = c.document_id
                WHERE c.embedding IS NOT NULL
                  AND (c.embedding <=> %s) <= %s
                  AND (
                      d.visibility = ANY(%s::text[])
                      OR (%s::text IS NOT NULL AND lower(COALESCE(d.owner_user, d.ingested_by, '')) = lower(%s))
                  )
                  AND (%s::text IS NULL OR COALESCE(d.domain, 'household') = %s)
                  AND (
                      %s::boolean
                      OR NOT EXISTS (
                          SELECT 1 FROM documents sup
                          WHERE sup.supersedes_document_id = d.id
                            AND sup.status = 'processed'
                            AND COALESCE(sup.domain, 'household') = COALESCE(d.domain, 'household')
                            AND (
                                sup.visibility = ANY(%s::text[])
                                OR (%s::text IS NOT NULL AND lower(COALESCE(sup.owner_user, sup.ingested_by, '')) = lower(%s))
                            )
                      )
                  )
                  AND (
                      %s::text IS NULL
                      OR EXISTS (SELECT 1 FROM unnest(d.people) AS p WHERE lower(p) = lower(%s))
                      OR EXISTS (SELECT 1 FROM unnest(d.entities) AS ent WHERE lower(ent) = lower(%s))
                  )
                  AND (%s::text IS NULL OR lower(d.category) = lower(%s))
                  AND (%s::date IS NULL OR COALESCE(d.doc_date::date, d.ingested_at::date) >= %s::date)
                  AND (%s::date IS NULL OR COALESCE(d.doc_date::date, d.ingested_at::date) <= %s::date)
                ORDER BY c.embedding <=> %s
                LIMIT 25
            ),
            keyword AS (
                SELECT
                    c.id,
                    ROW_NUMBER() OVER (
                        ORDER BY ts_rank_cd(c.tsv, websearch_to_tsquery('english', %s)) DESC
                    ) AS rank
                FROM chunks c
                JOIN documents d ON d.id = c.document_id
                WHERE c.tsv @@ websearch_to_tsquery('english', %s)
                  AND (
                      d.visibility = ANY(%s::text[])
                      OR (%s::text IS NOT NULL AND lower(COALESCE(d.owner_user, d.ingested_by, '')) = lower(%s))
                  )
                  AND (%s::text IS NULL OR COALESCE(d.domain, 'household') = %s)
                  AND (
                      %s::boolean
                      OR NOT EXISTS (
                          SELECT 1 FROM documents sup
                          WHERE sup.supersedes_document_id = d.id
                            AND sup.status = 'processed'
                            AND COALESCE(sup.domain, 'household') = COALESCE(d.domain, 'household')
                            AND (
                                sup.visibility = ANY(%s::text[])
                                OR (%s::text IS NOT NULL AND lower(COALESCE(sup.owner_user, sup.ingested_by, '')) = lower(%s))
                            )
                      )
                  )
                  AND (
                      %s::text IS NULL
                      OR EXISTS (SELECT 1 FROM unnest(d.people) AS p WHERE lower(p) = lower(%s))
                      OR EXISTS (SELECT 1 FROM unnest(d.entities) AS ent WHERE lower(ent) = lower(%s))
                  )
                  AND (%s::text IS NULL OR lower(d.category) = lower(%s))
                  AND (%s::date IS NULL OR COALESCE(d.doc_date::date, d.ingested_at::date) >= %s::date)
                  AND (%s::date IS NULL OR COALESCE(d.doc_date::date, d.ingested_at::date) <= %s::date)
                LIMIT 25
            ),
            fused AS (
                SELECT
                    COALESCE(s.id, k.id) AS chunk_id,
                    COALESCE(1.0 / (60 + s.rank), 0.0) + COALESCE(1.0 / (60 + k.rank), 0.0) AS rrf_score,
                    s.cosine_sim,
                    (k.id IS NOT NULL) AS keyword_match
                FROM semantic s
                FULL OUTER JOIN keyword k ON s.id = k.id
            )
            SELECT
                d.id AS document_id,
                d.title,
                d.doc_date,
                d.ingested_at,
                d.source_type,
                d.category,
                d.people,
                d.entities,
                d.tags,
                d.s3_bucket,
                d.s3_key,
                d.visibility,
                COALESCE(d.domain, 'household') AS domain,
                d.owner_user,
                c.chunk_index,
                c.content,
                round(f.rrf_score::numeric, 6) AS rrf_score,
                f.keyword_match,
                CASE
                    WHEN f.cosine_sim IS NOT NULL THEN round(f.cosine_sim::numeric, 4)
                    ELSE NULL
                END AS cosine_similarity
            FROM fused f
            JOIN chunks c ON c.id = f.chunk_id
            JOIN documents d ON d.id = c.document_id
            ORDER BY f.rrf_score DESC
            LIMIT %s
            """,
            (
                q_vec,
                q_vec,
                q_vec,
                max_cosine_dist,
                allowed_circles,
                current_user,
                current_user,
                domain_filter,
                domain_filter,
                include_superseded,
                allowed_circles,
                current_user,
                current_user,
                canonical_filter,
                canonical_filter,
                canonical_filter,
                category,
                category,
                date_from,
                date_from,
                date_to,
                date_to,
                q_vec,
                query,
                query,
                allowed_circles,
                current_user,
                current_user,
                domain_filter,
                domain_filter,
                include_superseded,
                allowed_circles,
                current_user,
                current_user,
                canonical_filter,
                canonical_filter,
                canonical_filter,
                category,
                category,
                date_from,
                date_from,
                date_to,
                date_to,
                limit,
            ),
        ).fetchall()

    items = [dict(r) for r in rows]
    filtered = filter_relevant_chunks(items, relative_dropoff=relative_dropoff)
    return apply_first_person_boost(filtered, query=query, current_user=current_user, score_key="rrf_score")


def filter_relevant_chunks(
    items: list[dict[str, Any]],
    relative_dropoff: float = 0.14,
) -> list[dict[str, Any]]:
    """Drop weak semantic-only tail results when a strong semantic match exists."""
    if not items:
        return []
    sims = [float(r["cosine_similarity"]) for r in items if r.get("cosine_similarity") is not None]
    top_sim = max(sims) if sims else 0.0
    cutoff = (top_sim - relative_dropoff) if top_sim >= 0.65 else 0.0

    filtered: list[dict[str, Any]] = []
    for row in items:
        if row.get("keyword_match"):
            filtered.append(row)
            continue
        sim = float(row["cosine_similarity"]) if row.get("cosine_similarity") is not None else 0.0
        if sim >= cutoff:
            filtered.append(row)
    return filtered


def get_document_by_id(
    document_id: str | UUID,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    is_admin: bool = False,
) -> dict[str, Any] | None:
    scope = AccessScope.from_user(current_user, user_circles, is_admin=is_admin)
    allowed_circles = scope.allowed_circles
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT
                id, source_type, title, raw_text, summary,
                s3_bucket, s3_key, mime_type, doc_date, ingested_at,
                ingested_by, category, people, entities, tags, metadata,
                status, error_message, progress_stage, progress_detail,
                visibility, COALESCE(domain, 'household') AS domain,
                owner_user, external_source, external_id,
                external_url, parent_document_id, supersedes_document_id
            FROM documents
            WHERE id = %s::uuid
              AND (
                  visibility = ANY(%s::text[])
                  OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, ingested_by, '')) = lower(%s))
              )
            """,
            (str(document_id), allowed_circles, current_user, current_user),
        ).fetchone()
        if not row:
            return None
        doc = dict(row)
        # Enforce domain policy even when fetching directly by document UUID
        if not scope.can_mutate_or_delete(doc.get("owner_user"), doc.get("ingested_by")):
            domain_circles = scope.shared_circles_for_domain(doc.get("domain"))
            if (doc.get("visibility") or "household") not in domain_circles:
                return None

        events = conn.execute(
            """
            SELECT
                id, event_date, date_precision, people, entities,
                category, title, provider_or_location, details
            FROM events
            WHERE document_id = %s::uuid
            ORDER BY event_date DESC
            """,
            (str(document_id),),
        ).fetchall()
        doc["events"] = [dict(e) for e in events]

        sup_circles = scope.shared_circles_for_domain(doc.get("domain"))
        sup_row = conn.execute(
            """
            SELECT id, title, ingested_at
            FROM documents
            WHERE supersedes_document_id = %s::uuid
              AND status = 'processed'
              AND COALESCE(domain, 'household') = %s
              AND (
                  visibility = ANY(%s::text[])
                  OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, ingested_by, '')) = lower(%s))
              )
            ORDER BY ingested_at DESC
            LIMIT 1
            """,
            (
                str(document_id),
                doc.get("domain") or "household",
                sup_circles,
                current_user,
                current_user,
            ),
        ).fetchone()
        doc["superseded_by"] = (
            {"document_id": str(sup_row["id"]), "title": sup_row["title"], "ingested_at": sup_row["ingested_at"]}
            if sup_row
            else None
        )

    if doc.get("s3_bucket") and doc.get("s3_key"):
        doc["file_url"] = f"/api/documents/{doc['id']}/file"

    return doc
