"""Fixed replies and the checks that keep QTO Assistant inside the saved PDF context.

Everything here is plain code: no model decides whether an answer may be shown. A reply is only shown when each
citation quotes the supplied evidence and every number-bearing token in the answer is printed in that evidence.
"""

import re

GREETING = ("Hello! I'm QTO Assistant. What would you like to know about your project? "
            "I have all the context of your project, so please ask me a question.")
NO_ANSWER = "I'm sorry, I don't have an answer to that."
NOT_SURE = ("I'm not sure about this one. I could not find a reliable answer in the saved PDF text, "
            "so please check the drawings yourself.")


def not_sure(evidence=()) -> str:
    """The honest reply for a project question that cannot be answered, pointing at the sheets that came closest."""
    places = []
    for item in evidence or ():
        number, page = item.get("sheet_number") or "", item.get("page_number")
        label = f"{number} (page {page})" if number and page else number or (f"page {page}" if page else "")
        if label and label not in places and item.get("kind") != "outline":
            places.append(label)
    if not places:
        return NOT_SURE
    return f"{NOT_SURE} The closest sheets I found are {', '.join(places[:4])}."
OTHER_TRADE = "I'm currently a drywall assistant, so I can only help with drywall questions."
UNAVAILABLE = "The assistant is temporarily unavailable. Please try again in a moment."
NOT_READY = "Your project documents are still being read. Please try again in a moment."
EMPTY_QUESTION = "Please type a question about your project."

MIN_QUOTE_CHARS = 6
MAX_ANSWER_CHARS = 2400

_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "″": '"', "′": "'",
                         "–": "-", "—": "-", "‑": "-", " ": " "})
GREETING_WORDS = {
    "hi", "hii", "hello", "hellow", "helo", "hey", "heya", "salam", "salaam", "assalam", "assalamualaikum",
    "assalamoalaikum", "aoa", "o", "alaikum", "alaykum", "good", "morning", "afternoon", "evening", "there", "yo",
    "greetings", "bot", "assistant", "qto", "ji", "bhai", "sir", "mam", "madam", "please", "plz",
}
_LIST_MARKER = re.compile(r"^\s*(?:\d{1,2}[.)]|[-*•])\s+", re.M)
_EDGE = ".,;:!?()[]{}*_`<>"
_NUMBER_WORDS = {"one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"}


def normalize(text: str) -> str:
    """Case-fold, unify quotes and dashes, and collapse whitespace for comparing quotes to evidence."""
    return re.sub(r"\s+", " ", str(text or "").translate(_QUOTES)).casefold().strip()


def tag_key(tag: str) -> str:
    return re.sub(r"[\s\-.]", "", normalize(tag))


def is_greeting(message: str) -> bool:
    """A message made only of greeting words (hi, hello, salam, good morning)."""
    words = re.findall(r"[a-z]+", normalize(message))
    return 0 < len(words) <= 5 and all(word in GREETING_WORDS for word in words)


def filter_tags(tags, known_tags) -> list[str]:
    """Keep only tags that exist in the project, in their printed spelling, whatever separators were typed."""
    by_key = {tag_key(tag): tag for tag in known_tags or [] if tag}
    kept: list[str] = []
    for tag in tags if isinstance(tags, list) else []:
        match = by_key.get(tag_key(tag)) if isinstance(tag, str) else None
        if match and match not in kept:
            kept.append(match)
    return kept


def verify_citations(citations, evidence_by_id: dict[str, dict]) -> list[dict]:
    """Drop every citation whose evidence id is unknown or whose quote is not in that evidence's text."""
    valid: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in citations if isinstance(citations, list) else []:
        if not isinstance(item, dict):
            continue
        evidence_id, quote = item.get("evidence_id"), item.get("quote")
        evidence = evidence_by_id.get(evidence_id) if isinstance(evidence_id, str) else None
        if evidence is None or not isinstance(quote, str):
            continue
        needle = normalize(quote)
        if len(needle) < MIN_QUOTE_CHARS or needle not in normalize(evidence.get("text", "")):
            continue
        key = (evidence_id, needle)
        if key not in seen:
            seen.add(key)
            valid.append({"evidence_id": evidence_id, "quote": quote.strip()})
    return valid


def _digit_tokens(text: str) -> list[str]:
    tokens = []
    for raw in _LIST_MARKER.sub("", str(text or "").translate(_QUOTES)).split():
        token = raw.strip(_EDGE).strip("'\"").strip(_EDGE)
        if token and any(char.isdigit() for char in token):
            tokens.append(token.casefold())
    return tokens


def unsupported_tokens(answer: str, evidence_texts, allowed_text: str = "") -> list[str]:
    """Number-bearing tokens (5/8", 2A, A-401, 12) that appear in the answer but in none of the evidence.

    List markers ("1.", "- ") and the spelled-out words one to ten are ignored. Tokens the user typed themselves
    (`allowed_text`) may be repeated back, since echoing a question is not a claim about the project.
    """
    haystack = normalize(" ".join(evidence_texts))
    own = normalize(allowed_text)
    missing: list[str] = []
    for token in _digit_tokens(answer):
        if token in _NUMBER_WORDS or token in haystack or token in own:
            continue
        # A plural or possessive of a supported token ("2A's", "3As") is the same claim.
        if token.rstrip("s").rstrip("'") in haystack:
            continue
        if token not in missing:
            missing.append(token)
    return missing


def clean_answer(answer: str) -> str:
    text = re.sub(r"\n{3,}", "\n\n", str(answer or "").strip())
    return text[:MAX_ANSWER_CHARS].rstrip()
