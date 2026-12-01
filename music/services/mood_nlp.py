import re
from typing import Any

CANONICAL_MOOD_LABELS: dict[str, str] = {
    "love": "In love",
    "sad": "Sad / hurt",
    "calm": "Calm",
    "focus": "Focused",
    "happy": "Happy",
    "energy": "Energized",
}

CLARIFICATION_QUESTION = (
    "Could you share a little more about the vibe you want—something calm and comforting, "
    "focused for studying, romantic, or upbeat to lift your mood?"
)

CLARIFICATION_CHOICES: list[dict[str, str]] = [
    {"label": "◌ Calm & comforting", "prompt": "I want something calm and comforting"},
    {"label": "◎ Need to focus", "prompt": "Help me focus while studying"},
    {"label": "♡ Falling in love", "prompt": "Songs that feel like falling in love"},
    {"label": "☀ Lift me up", "prompt": "Lift me up with something happy and upbeat"},
]

# Contrast / intent pivot phrases ordered longest-first.
# Pivots marked "desire" indicate the clause expresses what the listener wants next.
_PIVOT_SPECS: tuple[tuple[str, str], ...] = (
    ("gusto ko maging", "desire"),
    ("gusto kong maging", "desire"),
    ("gusto kong", "desire"),
    ("gusto ko ng", "desire"),
    ("kailangan ko ng", "desire"),
    ("want to feel", "desire"),
    ("need to feel", "desire"),
    ("want something", "desire"),
    ("need something", "desire"),
    ("looking for", "desire"),
    ("music to", "desire"),
    ("songs to", "desire"),
    ("help me", "desire"),
    ("make me", "desire"),
    ("kaya lang", "contrast"),
    ("instead", "contrast"),
    ("however", "contrast"),
    ("though", "contrast"),
    ("pero", "contrast"),
    ("kaso", "contrast"),
    ("but", "contrast"),
    ("yet", "contrast"),
)

_PIVOT_REGEX = re.compile(
    r"(?:[.!?;,\n]+|\b(?:"
    + "|".join(re.escape(phrase) for phrase, _ in _PIVOT_SPECS)
    + r")\b)",
    re.IGNORECASE,
)

_DESIRE_CUE_REGEX = re.compile(
    r"\b(?:"
    r"want|need|help\s+me|make\s+me|music\s+to|songs\s+to|looking\s+for|"
    r"lift\s+me|cheer\s+me|pump\s+me|calm\s+me|"
    r"gusto\s+ko|gusto\s+kong|kailangan\s+ko|para\s+maging|instead"
    r")\b",
    re.IGNORECASE,
)

# Negation tokens checked within a 24-character lookbehind window before a mood match.
_NEGATION_REGEX = re.compile(
    r"\b(?:not|no|don't|dont|do\s+not|doesn't|doesnt|isn't|isnt|without|avoid|avoiding|less|ayoko|ayaw|huwag|wag)\b",
    re.IGNORECASE,
)

# Distress state words map to comforting "calm" when affirmative, without negating "calm" if negated.
_DISTRESS_TO_CALM_TERMS: tuple[str, ...] = (
    "stressed out",
    "overwhelmed",
    "overthinking",
    "anxious",
    "anxiety",
    "stressed",
    "pagod",
    "burnout",
)

# Canonical English + Taglish mood lexicon (phrases ordered longest-first per mood).
MOOD_LEXICON: dict[str, tuple[str, ...]] = {
    "love": (
        "falling in love",
        "love songs",
        "love song",
        "in love",
        "pag-ibig",
        "pagibig",
        "romantiko",
        "romantic",
        "romance",
        "butterflies",
        "affection",
        "heartfelt",
        "lambing",
        "harana",
        "inlove",
        "kilig",
        "mahal",
        "crush",
        "sweet",
        "love",
    ),
    "sad": (
        "in my feelings",
        "broken hearted",
        "brokenhearted",
        "moving on",
        "heartbroken",
        "heartbreak",
        "melancholic",
        "melancholy",
        "depressing",
        "depressed",
        "malungkot",
        "masakit",
        "sadness",
        "hurting",
        "lungkot",
        "gloomy",
        "lonely",
        "crying",
        "iniwan",
        "senti",
        "hugot",
        "grief",
        "sakit",
        "luha",
        "iyak",
        "bigo",
        "hurt",
        "down",
        "blue",
        "sad",
    ),
    "calm": (
        "calm me down",
        "calm down",
        "wind down",
        "relax lang",
        "comforting",
        "peaceful",
        "relaxing",
        "soothing",
        "kalmado",
        "comfort",
        "pahinga",
        "payapa",
        "presko",
        "unwind",
        "gentle",
        "soothe",
        "breathe",
        "kalma",
        "peace",
        "relax",
        "chill",
        "quiet",
        "sleep",
        "rainy",
        "calm",
        "soft",
    ),
    "focus": (
        "deep work",
        "locked in",
        "mag-aral",
        "mag aral",
        "concentration",
        "concentrate",
        "instrumental",
        "productivity",
        "productive",
        "studying",
        "homework",
        "trabaho",
        "focused",
        "reading",
        "coding",
        "review",
        "pokus",
        "focus",
        "study",
        "aral",
        "exam",
    ),
    "happy": (
        "lift me up",
        "cheer me up",
        "good vibes",
        "good mood",
        "feel good",
        "nakangiti",
        "uplifting",
        "cheerful",
        "brighten",
        "optimistic",
        "celebrate",
        "happiness",
        "grateful",
        "smiling",
        "masaya",
        "uplift",
        "joyful",
        "happy",
        "sunny",
        "smile",
        "saya",
        "joy",
    ),
    "energy": (
        "buhay na buhay",
        "pump me up",
        "pumped up",
        "working out",
        "work out",
        "adrenaline",
        "energized",
        "energetic",
        "energize",
        "workout",
        "dancing",
        "running",
        "masigla",
        "ganado",
        "upbeat",
        "cardio",
        "energy",
        "hataw",
        "sigla",
        "lakas",
        "party",
        "dance",
        "power",
        "hyped",
        "hype",
        "gym",
    ),
}

_COMPILED_MOOD_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = []
for _slug, _terms in MOOD_LEXICON.items():
    for _term in _terms:
        _COMPILED_MOOD_PATTERNS.append(
            (
                _slug,
                _term,
                re.compile(r"\b" + re.escape(_term) + r"\b", re.IGNORECASE),
            )
        )
# Match longer multi-word phrases before shorter single words.
_COMPILED_MOOD_PATTERNS.sort(key=lambda entry: len(entry[1]), reverse=True)

_COMPILED_DISTRESS_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\b" + re.escape(term) + r"\b", re.IGNORECASE)
    for term in _DISTRESS_TO_CALM_TERMS
]

_ACTIVITY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "studying",
        re.compile(r"\b(?:study|studying|homework|exam|review|aral|mag-aral|mag\s+aral|reading)\b", re.IGNORECASE),
    ),
    (
        "workout",
        re.compile(r"\b(?:workout|work\s+out|working\s+out|gym|running|cardio)\b", re.IGNORECASE),
    ),
    (
        "working",
        re.compile(r"\b(?:deep\s+work|coding|productive|productivity|trabaho)\b", re.IGNORECASE),
    ),
    (
        "resting",
        re.compile(r"\b(?:sleep|unwind|wind\s+down|relax|pahinga|rest)\b", re.IGNORECASE),
    ),
    (
        "commuting",
        re.compile(r"\b(?:commute|commuting|driving|biyahe)\b", re.IGNORECASE),
    ),
)

_HIGH_ENERGY_REGEX = re.compile(
    r"\b(?:workout|work\s+out|gym|running|cardio|hype|hyped|upbeat|party|dance|dancing|pump|energized|energetic|energy|masigla|hataw|lakas)\b",
    re.IGNORECASE,
)
_LOW_ENERGY_REGEX = re.compile(
    r"\b(?:calm|calming|comfort|comforting|soothing|gentle|soft|quiet|sleep|chill|relax|relaxing|unwind|pahinga|kalma|payapa)\b",
    re.IGNORECASE,
)


def _normalize_text(raw_text: str) -> str:
    cleaned = (raw_text or "").lower()
    cleaned = cleaned.replace("’", "'").replace("‘", "'")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _is_negated_within_window(clause: str, match_start: int, window: int = 24) -> bool:
    """Return True if a negation token ends within `window` characters before `match_start`."""
    search_start = max(0, match_start - window - 12)
    prefix = clause[search_start:match_start]
    for neg_match in _NEGATION_REGEX.finditer(prefix):
        distance = len(prefix) - neg_match.end()
        if 0 <= distance <= window:
            return True
    return False


def _split_clauses_with_roles(normalized_text: str) -> list[tuple[str, bool]]:
    """
    Split normalized prompt text on sentence delimiters and contrast/desire pivots.
    Returns `(clause_text, is_post_pivot_or_desire)` tuples in chronological order.
    """
    if not normalized_text:
        return []

    clauses: list[tuple[str, bool]] = []
    last_end = 0
    post_pivot = False

    for match in _PIVOT_REGEX.finditer(normalized_text):
        segment = normalized_text[last_end:match.start()].strip()
        pivot_token = match.group(0).strip().lower()
        if segment:
            has_desire = post_pivot or bool(_DESIRE_CUE_REGEX.search(segment))
            clauses.append((segment, has_desire))

        # Any contrast or desire pivot transitions subsequent clauses into desired-intent context.
        if any(phrase in pivot_token for phrase, _ in _PIVOT_SPECS):
            post_pivot = True
        last_end = match.end()

    tail = normalized_text[last_end:].strip()
    if tail:
        has_desire = post_pivot or bool(_DESIRE_CUE_REGEX.search(tail))
        clauses.append((tail, has_desire))

    return clauses


def _extract_clause_mood_hits(clause: str) -> list[tuple[int, str, bool]]:
    """
    Find non-overlapping `(position, mood_slug, is_negated)` hits inside a single clause,
    sorted in reading order.
    """
    occupied_spans: list[tuple[int, int]] = []
    hits: list[tuple[int, str, bool]] = []

    for slug, _phrase, pattern in _COMPILED_MOOD_PATTERNS:
        for match in pattern.finditer(clause):
            start, end = match.span()
            if any(not (end <= s or start >= e) for s, e in occupied_spans):
                continue
            occupied_spans.append((start, end))
            negated = _is_negated_within_window(clause, start, window=24)
            hits.append((start, slug, negated))

    for distress_pattern in _COMPILED_DISTRESS_PATTERNS:
        for match in distress_pattern.finditer(clause):
            start, end = match.span()
            if any(not (end <= s or start >= e) for s, e in occupied_spans):
                continue
            occupied_spans.append((start, end))
            if not _is_negated_within_window(clause, start, window=24):
                # Listener is expressing stress/overwhelm -> needs calming comfort.
                hits.append((start, "calm", False))

    hits.sort(key=lambda item: item[0])
    return hits


def _detect_activity(normalized_text: str) -> str:
    for activity_name, pattern in _ACTIVITY_PATTERNS:
        if pattern.search(normalized_text):
            return activity_name
    return ""


def _detect_energy(normalized_text: str, target_moods: list[str]) -> str:
    if _HIGH_ENERGY_REGEX.search(normalized_text) and not _LOW_ENERGY_REGEX.search(normalized_text):
        return "high"
    if _LOW_ENERGY_REGEX.search(normalized_text):
        return "low"
    if "energy" in target_moods:
        return "high"
    if "calm" in target_moods or "sad" in target_moods:
        return "low"
    return "medium"


def interpret_listening_intent(prompt_text: str) -> dict[str, Any]:
    """
    Deterministically interpret an English or Taglish mood prompt into structured listening intent.

    Returns:
        {
            "prompt": str,
            "current_moods": list[str],
            "desired_moods": list[str],
            "target_moods": list[str],
            "avoided_moods": list[str],
            "energy": "low" | "medium" | "high",
            "activity": str,
            "confidence": float,
            "needs_clarification": bool,
            "clarification_question": str,
            "clarification_choices": list[dict[str, str]],
        }
    """
    raw_prompt = (prompt_text or "").strip()
    normalized = _normalize_text(raw_prompt)

    if not normalized:
        return {
            "prompt": raw_prompt,
            "current_moods": [],
            "desired_moods": [],
            "target_moods": [],
            "avoided_moods": [],
            "energy": "medium",
            "activity": "",
            "confidence": 0.0,
            "needs_clarification": True,
            "clarification_question": CLARIFICATION_QUESTION,
            "clarification_choices": list(CLARIFICATION_CHOICES),
        }

    clauses = _split_clauses_with_roles(normalized)
    current_moods: list[str] = []
    desired_moods: list[str] = []
    avoided_moods: list[str] = []
    total_signal_hits = 0

    for clause_idx, (clause_text, is_desire_clause) in enumerate(clauses):
        hits = _extract_clause_mood_hits(clause_text)
        for _pos, slug, is_negated in hits:
            total_signal_hits += 1
            if is_negated:
                if slug not in avoided_moods:
                    avoided_moods.append(slug)
                if slug in desired_moods:
                    desired_moods.remove(slug)
            else:
                # Positive request in a later clause supersedes an earlier negation.
                if clause_idx > 0 and slug in avoided_moods:
                    avoided_moods.remove(slug)

                if is_desire_clause:
                    if slug not in desired_moods:
                        desired_moods.append(slug)
                else:
                    if slug not in current_moods:
                        current_moods.append(slug)

    activity = _detect_activity(normalized)
    if activity == "studying" and "focus" not in desired_moods and "focus" not in avoided_moods:
        desired_moods.append("focus")
        total_signal_hits += 1
    elif activity == "workout" and "energy" not in desired_moods and "energy" not in avoided_moods:
        desired_moods.append("energy")
        total_signal_hits += 1

    # Low-confidence / vague input check
    if total_signal_hits == 0 and not current_moods and not desired_moods and not avoided_moods:
        return {
            "prompt": raw_prompt,
            "current_moods": [],
            "desired_moods": [],
            "target_moods": [],
            "avoided_moods": [],
            "energy": "medium",
            "activity": activity,
            "confidence": 0.15,
            "needs_clarification": True,
            "clarification_question": CLARIFICATION_QUESTION,
            "clarification_choices": list(CLARIFICATION_CHOICES),
        }

    # Resolve target_moods: desired_moods take priority over initial current_moods,
    # always excluding active avoided_moods.
    if desired_moods:
        target_moods = [m for m in desired_moods if m not in avoided_moods]
    else:
        target_moods = [m for m in current_moods if m not in avoided_moods]

    # If the user only stated what they want to avoid (e.g., "pero ayoko ng malungkot"),
    # provide gentle comforting/uplifting fallbacks that respect avoided_moods.
    if not target_moods and avoided_moods:
        for fallback_slug in ("calm", "happy", "focus"):
            if fallback_slug not in avoided_moods:
                target_moods.append(fallback_slug)
            if len(target_moods) >= 2:
                break

    energy = _detect_energy(normalized, target_moods)

    base_conf = 0.68
    signal_bonus = min(0.22, 0.08 * max(0, total_signal_hits - 1))
    contrast_bonus = 0.06 if (desired_moods and (avoided_moods or current_moods)) else 0.0
    confidence = round(min(0.96, base_conf + signal_bonus + contrast_bonus), 2)

    return {
        "prompt": raw_prompt,
        "current_moods": current_moods,
        "desired_moods": desired_moods,
        "target_moods": target_moods,
        "avoided_moods": avoided_moods,
        "energy": energy,
        "activity": activity,
        "confidence": confidence,
        "needs_clarification": False,
        "clarification_question": "",
        "clarification_choices": [],
    }


def score_note_mood_associations(note_text: str) -> dict[str, float]:
    """
    Extract positive mood association weights (`{mood_slug: score}`) from a Listener's
    free-text `SongFeeling.note`, ignoring negated mood words.
    """
    normalized = _normalize_text(note_text)
    if not normalized:
        return {}

    scores: dict[str, float] = {}
    for clause_text, _is_desire in _split_clauses_with_roles(normalized):
        for _pos, slug, is_negated in _extract_clause_mood_hits(clause_text):
            if is_negated:
                continue
            scores[slug] = min(1.5, scores.get(slug, 0.0) + 1.0)
    return scores
