import re


def chunk_text(text: str, max_chars: int = 1200, overlap_chars: int = 180) -> list[str]:
    """Split text into overlapping chunks preferring paragraph and sentence boundaries."""
    cleaned = re.sub(r"\r\n?", "\n", text).strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    paragraphs = [p.strip() for p in re.split(r"\n{2,}", cleaned) if p.strip()]
    chunks: list[str] = []
    current = ""

    def flush(buf: str) -> str:
        buf = buf.strip()
        if buf:
            chunks.append(buf)
        if overlap_chars <= 0 or len(buf) <= overlap_chars:
            return ""
        tail = buf[-overlap_chars:]
        # Avoid starting overlap mid-word when possible
        first_space = tail.find(" ")
        return tail[first_space + 1 :] if 0 < first_space < len(tail) // 2 else tail

    for para in paragraphs:
        if len(para) <= max_chars:
            candidate = f"{current}\n\n{para}".strip() if current else para
            if len(candidate) <= max_chars:
                current = candidate
            else:
                overlap = flush(current)
                current = f"{overlap}\n\n{para}".strip() if overlap else para
            continue

        # Long paragraph: split by sentence or hard window
        sentences = re.split(r"(?<=[.!?])\s+", para)
        for sentence in sentences:
            if len(sentence) > max_chars:
                # Hard slice oversized sentence/line
                if current:
                    current = flush(current)
                start = 0
                step = max(1, max_chars - overlap_chars)
                while start < len(sentence):
                    piece = sentence[start : start + max_chars].strip()
                    if piece:
                        chunks.append(piece)
                    start += step
                current = ""
                continue

            candidate = f"{current} {sentence}".strip() if current else sentence
            if len(candidate) <= max_chars:
                current = candidate
            else:
                overlap = flush(current)
                current = f"{overlap} {sentence}".strip() if overlap else sentence

    if current.strip():
        chunks.append(current.strip())

    return chunks
