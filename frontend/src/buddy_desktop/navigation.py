"""Conservative local recognition for clear slide navigation commands."""

import re
import unicodedata


def _tokens(value: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", value).casefold().strip()
    normalized = re.sub(r"\blet['’]s\b", "let us", normalized)
    return re.findall(r"[+-]?\d+|[^\W\d_]+", normalized)


def _safe_continuation(tokens: list[str]) -> bool:
    if not tokens:
        return True
    unsafe = {
        "if",
        "unless",
        "until",
        "only",
        "provided",
        "assuming",
        "depending",
        "not",
        "no",
        "never",
        "cannot",
        "without",
        "actually",
        "instead",
        "rather",
        "sorry",
        "wait",
        "cancel",
        "forget",
        "scratch",
        "but",
        "or",
    }
    if unsafe.intersection(tokens):
        return False
    if any(tokens[i : i + 2] == ["do", "not"] for i in range(len(tokens) - 1)):
        return False
    return tokens[0] in {
        "and",
        "as",
        "because",
        "since",
        "so",
        "then",
        "where",
        "which",
        "while",
        "we",
        "i",
        "you",
        "it",
        "this",
        "that",
        "the",
        "now",
        "um",
        "uh",
        "please",
    }


_CARDINALS = {
    **dict(
        zip(
            [
                "zero",
                "one",
                "two",
                "three",
                "four",
                "five",
                "six",
                "seven",
                "eight",
                "nine",
                "ten",
                "eleven",
                "twelve",
                "thirteen",
                "fourteen",
                "fifteen",
                "sixteen",
                "seventeen",
                "eighteen",
                "nineteen",
            ],
            range(20),
            strict=True,
        )
    ),
    "twenty": 20,
    "thirty": 30,
}
_ORDINALS = dict(
    zip(
        [
            "first",
            "second",
            "third",
            "fourth",
            "fifth",
            "sixth",
            "seventh",
            "eighth",
            "ninth",
            "tenth",
            "eleventh",
            "twelfth",
            "thirteenth",
            "fourteenth",
            "fifteenth",
            "sixteenth",
            "seventeenth",
            "eighteenth",
            "nineteenth",
            "twentieth",
            "thirtieth",
        ],
        (*range(1, 21), 30),
        strict=True,
    )
)


def _number(tokens: list[str]) -> int | None:
    if len(tokens) == 1:
        if re.fullmatch(r"[+-]?\d{1,9}", tokens[0]):
            return int(tokens[0])
        ordinal = re.fullmatch(r"(\d{1,3})(?:st|nd|rd|th)", tokens[0])
        if ordinal:
            value = int(ordinal.group(1))
            return value if value > 0 else None
        if tokens[0] in _CARDINALS:
            return _CARDINALS[tokens[0]]
        return _ORDINALS.get(tokens[0])
    if len(tokens) == 2:
        tens = {"twenty": 20, "thirty": 30}
        unit = (
            _ORDINALS.get(tokens[1])
            if tokens[1].endswith(("st", "nd", "rd", "th"))
            else _CARDINALS.get(tokens[1])
        )
        if tokens[0] in tens and unit is not None and 1 <= unit <= 9:
            return tens[tokens[0]] + unit % 10
    return None


def navigation_intent(text: str) -> tuple[str, int] | None:
    """Return a slide move only for an unambiguous imperative; otherwise defer to server."""
    normalized = unicodedata.normalize("NFKC", text).casefold().strip()
    if any(char in normalized for char in '?？"“”‘’«»'):
        return None
    tokens = _tokens(normalized)
    if not tokens:
        return None
    # Relative navigation. Keep the recognized command prefix small and strict.
    relative_patterns = (
        (
            r"^(?:please )?(?:let us )?"
            r"(?:(?:go|move|switch|advance) to (?:the )?)?"
            r"(next|previous) (?:slide|page)",
        ),
        (
            r"^(?:please )?(?:let us )?"
            r"(?:go|move) (forward|back|backward) (?:by )?one (?:slide|page)",
        ),
        (r"^(?:please )?(?:let us )?go back one (?:slide|page)",),
    )
    phrase = " ".join(tokens)
    # Short whole-sentence moves ("Okay, next.", "Let's move on.", "Go back a slide.") that
    # the server model handled least reliably (#243). Only the entire sentence counts, so
    # "moving on to costs" still goes to the contextual decision.
    short = re.fullmatch(
        r"(?:(?:ok|okay|alright|right|so|and|now) )*(?:please )?(?:let us )?"
        r"(?:(next)(?: one)?(?: please)?|(?:moving|move) on(?: please)?"
        r"|go (back) (?:a|one) (?:slide|page)|(back) (?:a|one) (?:slide|page)"
        r"|(?:go )?(back) one)",
        phrase,
    )
    if short:
        return ("relative", -1 if "back" in short.groups() else 1)
    for (pattern,) in relative_patterns:
        match = re.match(pattern, phrase)
        if match and _safe_continuation(tokens[len(_tokens(match.group(0))) :]):
            direction = match.group(1) if match.lastindex else "back"
            return ("relative", 1 if direction in {"next", "forward"} else -1)

    # Ordinal before slide/page: "go back to the first slide".
    ordinal = re.match(
        r"^(?:please )?(?:let us )?"
        r"(?:go|move|jump|navigate|switch|return) (?:back )?to "
        r"(?:the )?(.+?) (?:slide|page)",
        phrase,
    )
    if ordinal and _safe_continuation(tokens[len(_tokens(ordinal.group(0))) :]):
        value = _number(ordinal.group(1).split())
        if value is not None and value > 0:
            return ("absolute", value)

    prefixes = (
        r"^(?:please )?(?:let us )?"
        r"(?:go|move|jump|navigate|switch|turn) (?:to|over to) "
        r"(?:the )?(?:slide|page) (?:number )?",
        r"^(?:please )?(?:let us )?(?:go|move|return) back to (?:the )?(?:slide|page) (?:number )?",
        r"^(?:please )?show (?:me )?(?:the )?(?:slide|page) (?:number )?",
        r"^(?:please )?take me to (?:the )?(?:slide|page) (?:number )?",
        r"^(?:please )?i want to (?:go|move|jump) to (?:the )?(?:slide|page) (?:number )?",
    )
    for prefix in prefixes:
        match = re.match(prefix + r"(.+)", phrase)
        if not match:
            continue
        number_words = match.group(1).split()
        for end in range(len(number_words), 0, -1):
            value = _number(number_words[:end])
            if value is not None and _safe_continuation(number_words[end:]):
                return ("absolute", value)
    return None


# Spoken lead-ins before a command ("okay so highlight the total", "and now zoom into the
# table"). Without them the instant path missed most natural commands and left them to the
# slower contextual decision.
_LEAD_IN = (
    r"(?:(?:okay|ok|so|and|now|alright|right|well|then|um|uh|yeah|yes|good|great|"
    r"perfect|also) )*"
)
_REGION_COMMANDS = (
    (
        "zoom_region",
        rf"^{_LEAD_IN}(?:please )?(?:let us |can you |could you |can we |could we |now )?"
        r"(?:zoom (?:in )?(?:into|in on|on|onto|to)|zoom in|focus on|enlarge|magnify)\b ?",
    ),
    (
        "highlight_region",
        rf"^{_LEAD_IN}(?:please )?(?:let us |can you |could you |can we |could we |now )?"
        r"(?:highlight|emphasize|emphasise)\b ?",
    ),
)
_HEDGES = frozenset(
    [
        "if",
        "unless",
        "until",
        "only",
        "provided",
        "assuming",
        "depending",
        "not",
        "no",
        "never",
        "cannot",
        "without",
        "actually",
        "instead",
        "rather",
        "sorry",
        "wait",
        "cancel",
        "forget",
        "scratch",
        "but",
        "or",
        "later",
    ]
)
_FILLER = frozenset(
    [
        "the",
        "percent",
        "per",
        "cent",
        "a",
        "an",
        "this",
        "that",
        "these",
        "those",
        "in",
        "on",
        "of",
        "to",
        "into",
        "onto",
        "at",
        "please",
        "here",
        "there",
        "it",
        "its",
        "one",
        "slide",
        "page",
        "region",
        "area",
        "part",
        "section",
        "bit",
        "thing",
        "now",
        "for",
        "me",
        "us",
    ]
)


def region_intent(text: str) -> tuple[str, frozenset[str]] | None:
    """An explicit zoom/highlight command and the words naming its object, or None.

    Like navigation, only clear imperatives qualify; questions, negations and hedged
    phrases defer to the server's contextual decision.
    """
    normalized = unicodedata.normalize("NFKC", text).casefold().strip()
    if any(char in normalized for char in '?？"“”«»'):
        return None
    phrase = " ".join(_tokens(normalized))
    for tool, pattern in _REGION_COMMANDS:
        match = re.match(pattern, phrase)
        if not match:
            continue
        rest = phrase[match.end() :].split()
        if _HEDGES.intersection(rest) or any(
            rest[i : i + 2] == ["do", "not"] for i in range(len(rest) - 1)
        ):
            return None
        return tool, frozenset(word_stem(w) for w in rest if w not in _FILLER)
    return None


def word_stem(word: str) -> str:
    """A tiny plural/unit fold so "numbers" names "number" and "million" names "M"."""
    if word in _UNITS:
        return _UNITS[word]
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def action_words(*texts: str) -> frozenset[str]:
    return frozenset(word_stem(w) for text in texts for w in _tokens(text) if w not in _FILLER)


_RESET_COMMANDS = (
    r"^(?:please )?(?:let us |can you |could you |now )?"
    r"(?:remove|clear|hide|undo|turn off|get rid of) (?:the |that |this )?"
    r"(?:highlight|highlighting|zoom|focus)\b",
    r"^(?:please )?(?:let us |can you |could you |now )?(?:unhighlight|zoom out|unzoom)\b",
    r"^(?:please )?(?:let us |can you |could you |now )?(?:go )?back to the "
    r"(?:full|whole|entire) (?:slide|page|view)\b",
    r"^(?:please )?(?:let us |can you |could you |now )?show (?:me |us )?the "
    r"(?:full|whole|entire) (?:slide|page)\b",
    r"^(?:please )?(?:let us |can you |could you |now )?reset (?:the )?(?:view|zoom|slide)\b",
)
# Spoken units and their usual on-slide abbreviations ("48 million" vs "$48M").
_UNITS = {
    "million": "m",
    "millions": "m",
    "mn": "m",
    "billion": "b",
    "billions": "b",
    "bn": "b",
    "thousand": "k",
    "thousands": "k",
}


def reset_intent(text: str) -> bool:
    """A clear request to show the whole slide again ("remove the highlight", "zoom out")."""
    normalized = unicodedata.normalize("NFKC", text).casefold().strip()
    if any(char in normalized for char in '?？"“”«»'):
        return False
    phrase = " ".join(_tokens(normalized))
    for pattern in _RESET_COMMANDS:
        match = re.match(pattern, phrase)
        if match:
            rest = phrase[match.end() :].split()
            return not (
                _HEDGES.intersection(rest)
                or any(rest[i : i + 2] == ["do", "not"] for i in range(len(rest) - 1))
            )
    return False


def spoken_figures(text: str) -> tuple[tuple[str, str | None], ...]:
    """Figures a plain statement says aloud: ("48", "m") for "48 million", ("2024", None).

    Single digits without a unit are too common to identify anything. Questions, quotes,
    hedges and negations return nothing so the server's contextual decision handles them.
    """
    normalized = unicodedata.normalize("NFKC", text).casefold()
    if any(char in normalized for char in '?？"“”«»'):
        return ()
    if _HEDGES.intersection(_tokens(normalized)):
        return ()
    tokens = _figure_tokens(normalized)
    figures: list[tuple[str, str | None]] = []
    for index, token in enumerate(tokens):
        digits = token.replace(",", "")
        if not digits[:1].isdigit():
            continue
        following = word_stem(tokens[index + 1]) if index + 1 < len(tokens) else None
        unit = following if following in {"m", "b", "k"} else None
        if len(digits.replace(".", "")) >= 2 or unit is not None:
            figures.append((digits, unit))
    return tuple(figures)


def shows_figure(shown_text: str, figure: tuple[str, str | None]) -> bool:
    """Whether slide text shows the figure: "48" + "m" matches "$48M" and "48 million"."""
    tokens = [word_stem(w.replace(",", "")) for w in _figure_tokens(shown_text)]
    digits, unit = figure
    return any(
        token == digits
        and (unit is None or (index + 1 < len(tokens) and tokens[index + 1] == unit))
        for index, token in enumerate(tokens)
    )


def _figure_tokens(value: str) -> list[str]:
    """Words and whole numbers, keeping "48.5" and "1,200" as one token."""
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return re.findall(r"\d+(?:[.,]\d+)*|[^\W\d_]+", normalized)
