from .patterns import BASE64_RE, CODE_INDICATORS, HEX_RE


def is_quality_chunk(chunk_text: str) -> bool:
    """Check if a chunk contains meaningful natural-language content."""
    if not chunk_text or len(chunk_text.strip()) < 30:
        return False

    sample = chunk_text[:200].lower()
    indicator_count = sum(1 for indicator in CODE_INDICATORS if indicator.lower() in sample)
    if indicator_count > 3:
        return False

    special_count = sum(1 for char in chunk_text[:100] if not char.isalnum() and char not in " .,!?-\n")
    if special_count > len(chunk_text[:100]) * 0.4:
        return False

    if BASE64_RE.search(chunk_text):
        return False

    if HEX_RE.search(chunk_text):
        return False

    words = chunk_text.split()
    if len(words) < 5:
        return False

    avg_word_len = sum(len(word) for word in words[:10]) / min(10, len(words))
    if avg_word_len > 30:
        return False

    digit_count = sum(1 for char in chunk_text[:100] if char.isdigit())
    if digit_count > 40:
        return False

    return True
