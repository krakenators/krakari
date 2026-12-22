from datetime import date

from app.chunking import chunk_text
from app.schemas import ExtractionResult, NoteIngestRequest


def test_chunk_text_short_single_chunk() -> None:
    text = "Alex had his annual physical with Dr. Patel on Oct 12."
    assert chunk_text(text, max_chars=200) == [text]


def test_chunk_text_empty_returns_empty() -> None:
    assert chunk_text("   \n\n  ") == []


def test_chunk_text_splits_paragraphs_with_overlap() -> None:
    p1 = "Paragraph one describes Alex's doctor visit with Dr. Patel at Pediatric Associates."
    p2 = "Paragraph two lists the vaccinations received including flu and tetanus booster."
    p3 = "Paragraph three notes the follow-up appointment scheduled for next autumn."
    chunks = chunk_text(f"{p1}\n\n{p2}\n\n{p3}", max_chars=120, overlap_chars=25)
    assert len(chunks) >= 2
    assert all(len(c) <= 160 for c in chunks)
    assert "Dr. Patel" in chunks[0]
    assert "next autumn" in chunks[-1]


def test_extraction_schema_parses_events() -> None:
    raw = """
    {
      "title": "Alex Annual Physical",
      "summary": "Alex saw Dr. Patel for an annual physical and flu shot.",
      "doc_date": "2026-10-12",
      "category": "medical",
      "people": ["Alex"],
      "tags": ["physical", "flu-shot"],
      "events": [
        {
          "event_date": "2026-10-12",
          "date_precision": "day",
          "people": ["Alex"],
          "category": "doctor_visit",
          "title": "Annual physical",
          "provider_or_location": "Dr. Patel",
          "details": "Ears clear, flu shot administered"
        }
      ]
    }
    """
    parsed = ExtractionResult.model_validate_json(raw)
    assert parsed.doc_date == date(2026, 10, 12)
    assert len(parsed.events) == 1
    assert parsed.events[0].provider_or_location == "Dr. Patel"


def test_note_request_defaults() -> None:
    req = NoteIngestRequest(text="Changed the furnace filter today (16x25x1 MERV 11).")
    assert req.people == []
    assert req.tags == []
