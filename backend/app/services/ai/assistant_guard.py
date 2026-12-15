"""Fixed replies and the checks that keep QTO Assistant inside the saved PDF context.

Everything here is plain code: no model decides whether an answer may be shown. A reply is only shown when each
citation quotes the supplied evidence and every number-bearing token in the answer is printed in that evidence.
"""

import re

GREETING = ("Hello! I'm QTO Assistant. What would you like to know about your project? "
            "I answer from the saved context of your project drawings, so please ask me a question.")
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


def _printed(token: str, text: str) -> bool:
    """The token is printed in the text as a whole value, not as part of a longer one: "2" is not in "12 ft",
    "2.5" or "1/2", and "5/8" is not in "3-5/8"."""
    if not token:
        return False
    pattern = rf"(?<![0-9a-z./\-]){re.escape(token)}(?:\.0+)?(?![0-9a-z])(?![./\-]\d)"  # "20" is printed as "20.0"
    return re.search(pattern, text) is not None


# A number with a unit in the answer ("2 ft", "12'-0\"", "450 sq ft", "16 in") must be printed with a unit of the
# same kind in the evidence, so a length cannot borrow a number that the evidence uses for something else.
_UNIT_KINDS = (
    ("sqft", r"(?:sq\.?\s*(?:ft|feet)|square\s+(?:feet|foot)|sf\b|ft2|ft²)"),
    ("ft", r"(?:ft\b|feet\b|foot\b|lf\b|linear\s+(?:feet|ft)\b|'(?!')|’)"),
    ("in", r"(?:in\.|inch(?:es)?\b|\"|”|'')"),  # not a bare "in": "2 in the legend" is not 2 inches
)
_VALUE = r"(?<![0-9a-z./\-])(\d+(?:[.,]\d+)?)"


def _unit_values(text: str) -> set[tuple[str, str]]:
    found = set()
    for kind, unit in _UNIT_KINDS:
        for match in re.finditer(_VALUE + r"\s*-?\s*" + unit, text):
            value = match.group(1).replace(",", "")
            found.add((kind, value.rstrip("0").rstrip(".") if "." in value else value))  # "12.0 ft" is "12 ft"
    return found


def unsupported_tokens(answer: str, evidence_texts, allowed_text: str = "") -> list[str]:
    """Number-bearing tokens (5/8", 2A, A-401, 12) that appear in the answer but in none of the evidence.

    A token must be printed in the evidence as the same whole value ("2" is not supported by "12"), and a value with a
    unit ("2 ft") must be printed with a unit of the same kind. List markers ("1.", "- ") and the spelled-out words one
    to ten are ignored. Tokens the user typed themselves (`allowed_text`) may be repeated back, since echoing a
    question is not a claim about the project.
    """
    haystack = normalize(" ".join(evidence_texts))
    own = normalize(allowed_text)
    missing: list[str] = []
    for token in _digit_tokens(answer):
        if token in _NUMBER_WORDS or _printed(token, haystack) or _printed(token, own):
            continue
        # A plural or possessive of a supported token ("2A's", "3As") is the same claim.
        bare = token.rstrip("s").rstrip("'")
        if bare != token and _printed(bare, haystack):
            continue
        if re.fullmatch(r"\d+\.\d+", token) and _printed(token.rstrip("0").rstrip("."), haystack):
            continue  # "45.50" is the same value as the printed "45.5"
        if token not in missing:
            missing.append(token)
    supported = _unit_values(haystack) | _unit_values(own)
    for kind, value in sorted(_unit_values(normalize(answer))):
        if (kind, value) not in supported:
            label = f"{value} {kind}"
            if label not in missing:
                missing.append(label)
    return missing


# Drywall words an answer may only use when the evidence says the same (with the same meaning). Each group lists
# the ways the drawings and the app write one fact; the answer's word must have one of them in the evidence.
CLAIM_WORDS = (
    ("one-sided", r"one[\s-]sided|one side only|on one (?:side|face)|single[\s-]sided",
     r"one[\s-]sided|one side|one face|single side|interior side|exterior side|other side"),
    ("double sided", r"double[\s-]sided|different boards?(?: on each side)?",
     r"double[\s-]sided|different boards?|side a .{0,80} side b"),
    ("same board on both sides", r"(?:same|identical) board (?:on|each)|two[\s-]sided",
     r"same board|two[\s-]sided|each (?:side|face)|both (?:sides|faces)|ea\.? side"),
    ("Type X", r"type\s*['\"]?x['\"]?", r"type\s*['\"‘’“”]?\s*x"),
    ("cement board", r"cement(?:itious)? (?:board|backer)", r"cement(?:itious)? (?:board|backer|bd)"),
    ("shaftliner", r"shaft\s*liner", r"shaft\s*liner|shaft wall|1\" x 24\""),
    ("CMU / masonry", r"\bcmu\b|masonry", r"\bcmu\b|masonry|block"),
    ("concrete", r"\bconcrete\b", r"\bconcrete\b"),
    ("fire rating", r"\b\d\s*(?:hr|hour)s?\b(?:[\s-]+(?:fire[\s-]+)?rated)?", r"\b\d\s*-?\s*(?:hr|hour)s?\b"),
    ("insulation", r"insulation|batt", r"insulation|batt"),
)


def unsupported_claims(answer: str, evidence_texts) -> list[str]:
    """Drywall facts stated in words (one-sided, Type X, cement board, 2 hour rated...) that the evidence does not
    say. A plain chatbot can call a wall "double sided" or "Type X" from habit; here the evidence must say it."""
    text, haystack = normalize(answer), normalize(" ".join(evidence_texts))
    missing = []
    for label, said, backed in CLAIM_WORDS:
        # "2A is not double sided" denies the fact; only a statement that asserts it needs the evidence.
        asserted = [m for m in re.finditer(said, text, re.I) if not _NEGATED.search(text[max(0, m.start() - 24):m.start()])]
        if asserted and not re.search(backed, haystack, re.I):
            missing.append(label)
    return missing


def unsupported_subject_claims(answer: str, evidence: list[dict], question: str = "",
                               known_tags=()) -> list[str]:
    """Keep values and material claims with their cited wall, including shared traced-wall blocks.

    Subject text is produced by retrieval from catalog/run records, never supplied by the model.
    Untyped PDF text is scoped at its printed tag headings before checking its values.
    """
    tags = {tag_key(tag): tag for tag in known_tags if isinstance(tag, str) and tag.strip()}
    for item in evidence:
        tag = item.get("tag")
        if isinstance(tag, str) and tag:
            tags[tag_key(tag)] = tag
        for subject in item.get("subjects") or {}:
            tags[tag_key(subject)] = subject
        if item.get("kind") == "wall_definition" and not tag:
            found = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9.-]*)\s", item.get("text", ""))
            if found:
                tags.setdefault(tag_key(found[1]), found[1])
    if not tags:
        return []
    patterns = {}
    for key in tags:
        name = r"[\s.-]*".join(re.escape(char) for char in key)
        # Plain letter/numeric tags need a wall label; they are also articles and quantities.
        prefix = r"\b(?:wall(?:\s+type)?|partition(?:\s+type)?|tag|type)\s+" if key.isalpha() or key.isdigit() else ""
        patterns[key] = re.compile(r"(?<![\w/])" + prefix + name + r"(?![\w/])", re.I)

    def mentions(text):
        return {key for key, pattern in patterns.items() if pattern.search(text)}

    scopes = {key: [] for key in tags}
    for item in evidence:
        text = item.get("text", "")
        subjects = item.get("subjects") or {}
        if subjects:
            for tag, source in subjects.items():
                if source and source in text:  # clipped-out evidence cannot support an answer
                    scopes[tag_key(tag)].append(source)
            continue
        tag = item.get("tag")
        if tag and tag_key(tag) in scopes:
            scopes[tag_key(tag)].append(text)
            continue
        # Printed/extracted tag sections keep adjacent legend rows from borrowing values.
        active = set()
        for line in text.splitlines():
            named = mentions(line)
            if len(named) > 1:
                positions = sorted((match.start(), key) for key in named
                                   for match in patterns[key].finditer(line))
                for index, (start, key) in enumerate(positions):
                    end = positions[index + 1][0] if index + 1 < len(positions) else len(line)
                    scopes[key].append(line[start:end])
                active = {positions[-1][1]}
                continue
            if named:
                active = named
            if len(active) == 1:
                scopes[next(iter(active))].append(line)
    active = mentions(question)
    answered = mentions(answer)
    if active and answered and not active.intersection(answered):
        return ["the answer addresses a different wall than the question"]
    missing = []
    for line in re.split(r"\n+|(?<=[.!?;])\s+|\b(?:whereas|while)\b", answer, flags=re.I):
        named = mentions(line)
        if named:
            active = named
        if re.match(r"\s*(?:where|source|sources):", line, re.I):
            continue
        for key in active:
            if not scopes.get(key):
                if any(scopes.values()) and (_digit_tokens(line) or re.search(r"board|material|rated|concrete|masonry", line, re.I)):
                    missing.append(f"no cited source for wall {tags[key]}")
                continue
            # Other wall identifiers in a comparison are labels, not measurements.
            identifiers = " ".join(value for value in tags.values() if not tag_key(value).isdigit())
            values = unsupported_tokens(line, scopes[key], allowed_text=identifiers)
            claims = unsupported_claims(line, scopes[key])
            missing.extend(f"wall {tags[key]}: {value}" for value in values + claims)
    return list(dict.fromkeys(missing))


_NEGATED = re.compile(r"\b(?:not|no|isn'?t|is not|never|neither|nor|without)\b[^.;:]*$", re.I)


def clean_answer(answer: str) -> str:
    text = re.sub(r"\n{3,}", "\n\n", str(answer or "").strip())
    return text[:MAX_ANSWER_CHARS].rstrip()
