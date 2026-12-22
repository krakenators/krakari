-- =============================================================================
-- Example Retrieval Queries for family_brain
-- =============================================================================

-- 1. Temporal + Semantic Timeline Query:
--    "When was the last time Alex went to the doctor?"
--    Combines person filter + semantic match on event embedding + recency sort.
--
--    Parameters:
--      $1 = 'Alex'
--      $2 = query embedding vector(768) for "doctor visit medical appointment"
--      $3 = max cosine distance threshold (e.g. 0.45)
SELECT
    e.event_date,
    e.title,
    e.provider_or_location,
    e.details,
    e.category,
    d.source_type,
    d.s3_bucket,
    d.s3_key,
    1 - (e.embedding <=> $2::vector) AS similarity
FROM events e
LEFT JOIN documents d ON d.id = e.document_id
WHERE $1 = ANY(e.people)
  AND (
      e.category IN ('medical', 'doctor_visit', 'pediatrician')
      OR (e.embedding IS NOT NULL AND (e.embedding <=> $2::vector) < $3)
  )
ORDER BY e.event_date DESC
LIMIT 5;

-- 2. Hybrid Search (Reciprocal Rank Fusion: Dense Vector + Full-Text Keyword)
--    Combines semantic meaning (HNSW) with exact keyword/name hits (GIN tsvector).
--
--    Parameters:
--      $1 = raw text query (e.g. 'Dr. Patel amoxicillin')
--      $2 = query embedding vector(768)
--      $3 = optional person filter (NULL to search everyone)
WITH semantic AS (
    SELECT
        c.id,
        ROW_NUMBER() OVER (ORDER BY c.embedding <=> $2::vector) AS rank
    FROM chunks c
    JOIN documents d ON d.id = c.document_id
    WHERE ($3::text IS NULL OR $3 = ANY(d.people))
      AND c.embedding IS NOT NULL
    ORDER BY c.embedding <=> $2::vector
    LIMIT 20
),
keyword AS (
    SELECT
        c.id,
        ROW_NUMBER() OVER (ORDER BY ts_rank_cd(c.tsv, websearch_to_tsquery('english', $1)) DESC) AS rank
    FROM chunks c
    JOIN documents d ON d.id = c.document_id
    WHERE ($3::text IS NULL OR $3 = ANY(d.people))
      AND c.tsv @@ websearch_to_tsquery('english', $1)
    LIMIT 20
),
fused AS (
    SELECT
        COALESCE(s.id, k.id) AS chunk_id,
        COALESCE(1.0 / (60 + s.rank), 0.0) + COALESCE(1.0 / (60 + k.rank), 0.0) AS rrf_score
    FROM semantic s
    FULL OUTER JOIN keyword k ON s.id = k.id
)
SELECT
    d.id AS document_id,
    d.title,
    d.doc_date,
    d.source_type,
    d.people,
    d.s3_key,
    c.content,
    f.rrf_score
FROM fused f
JOIN chunks c ON c.id = f.chunk_id
JOIN documents d ON d.id = c.document_id
ORDER BY f.rrf_score DESC
LIMIT 8;
