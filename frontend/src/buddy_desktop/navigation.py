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


# Small lead-ins a command may start with (#286, #288): "okay so", "um", "can we"...
_COMMAND_LEAD = (
    r"^(?:(?:ok|okay|alright|right|so|and|now|then|um|uh|yeah|well) )*(?:please )?"
    r"(?:let us |can you |could you |can we |could we |now )?"
)


def navigation_intent(text: str) -> tuple[str, int] | None:
    """Return a slide move only for an unambiguous imperative; otherwise defer to server.

    ``("relative", n)`` moves n slides, ``("absolute", n)`` goes to slide n, and
    ``("last", 0)`` / ``("middle", 0)`` go to the deck's last or middle slide (#288).
    The command opens the sentence, after small lead-ins ("okay so", "can we"); what
    follows must be a safe continuation or another command ("next slide, next slide").
    """
    normalized = unicodedata.normalize("NFKC", text).casefold().strip()
    if any(char in normalized for char in '"“”‘’«»'):
        return None
    tokens = _tokens(normalized)
    if not tokens:
        return None
    # Questions defer to the contextual decision, except polite requests that speech-to-text
    # punctuates as questions: "Can we go to the next slide?" (#288).
    if any(char in normalized for char in "?？") and not re.match(
        r"(?:(?:ok|okay|alright|so|and|now|um|uh|yeah|well) )*(?:please )?"
        r"(?:can|could|would|will) (?:you|we) ",
        " ".join(tokens),
    ):
        return None
    # Relative navigation. Keep the recognized command prefix small and strict.
    relative_patterns = (
        (
            _COMMAND_LEAD + r"(?:(?:go|move|switch|advance|skip|jump|move on|moving on|"
            r"carry on|on) to (?:the )?|(?:let us )?(?:see|show|have|do) (?:the )?|the )?"
            r"(next|previous|prior) (?:slide|page)",
        ),
        (_COMMAND_LEAD + r"(?:go|move) (forward|back|backward) (?:by )?(?:one|a) (?:slide|page)",),
        (_COMMAND_LEAD + r"go back one (?:slide|page)",),
    )
    phrase = " ".join(tokens)
    # Short whole-sentence moves ("Okay, next.", "Let's move on.", "Go back a slide.") that
    # the server model handled least reliably (#243). Only the entire sentence counts, so
    # "moving on to costs" still goes to the contextual decision.
    short = re.fullmatch(
        r"(?:(?:ok|okay|alright|right|so|and|now|um|uh|yeah|well) )*(?:please )?(?:let us )?"
        r"(?:(next)(?: one)?(?: please)?|(?:moving|move) on(?: please)?"
        r"|go (back) (?:a|one) (?:slide|page)|(back) (?:a|one) (?:slide|page)"
        r"|(?:go )?(back) one|go (back)(?: please)?|(previous)(?: one)?(?: please)?)",
        phrase,
    )
    if short:
        return ("relative", -1 if {"back", "previous"} & set(short.groups()) else 1)
    for (pattern,) in relative_patterns:
        match = re.match(pattern, phrase)
        if match and _continues(tokens[len(_tokens(match.group(0))) :]):
            direction = match.group(1) if match.lastindex else "back"
            return ("relative", 1 if direction in {"next", "forward"} else -1)

    # A place in the deck: "go to the last slide", "the final one", "jump to the middle".
    position = re.match(
        _COMMAND_LEAD + r"(?:(?:go|move|jump|skip|navigate|switch|return|head|take us|take me) "
        r"(?:back |straight |right )?to |(?:let us )?(?:see|show|have) )?"
        r"(?:the )?(?:very )?(last|final|middle|first)"
        r"(?: (?:slide|page|one)| of the (?:deck|presentation|slides))",
        phrase,
    )
    if position and _continues(tokens[len(_tokens(position.group(0))) :]):
        place = position.group(1)
        return (
            ("absolute", 1) if place == "first" else ("middle" if place == "middle" else "last", 0)
        )

    # Ordinal before slide/page: "go back to the first slide".
    ordinal = re.match(
        _COMMAND_LEAD + r"(?:go|move|jump|navigate|switch|return) (?:back )?to "
        r"(?:the )?(.+?) (?:slide|page)",
        phrase,
    )
    if ordinal and _continues(tokens[len(_tokens(ordinal.group(0))) :]):
        value = _number(ordinal.group(1).split())
        if value is not None and value > 0:
            return ("absolute", value)

    prefixes = (
        _COMMAND_LEAD + r"(?:go|move|jump|navigate|switch|turn|skip) (?:to|over to) "
        r"(?:the )?(?:slide|page) (?:number )?",
        _COMMAND_LEAD + r"(?:go|move|return) back to (?:the )?(?:slide|page) (?:number )?",
        _COMMAND_LEAD + r"show (?:me |us )?(?:the )?(?:slide|page) (?:number )?",
        _COMMAND_LEAD + r"take (?:me|us) to (?:the )?(?:slide|page) (?:number )?",
        _COMMAND_LEAD + r"i want to (?:go|move|jump) to (?:the )?(?:slide|page) (?:number )?",
        # A bare "slide seven." names where to go; only a safe continuation may follow.
        _COMMAND_LEAD + r"(?:slide|page) (?:number )?",
    )
    for prefix in prefixes:
        match = re.match(prefix + r"(.+)", phrase)
        if not match:
            continue
        number_words = match.group(1).split()
        for end in range(len(number_words), 0, -1):
            value = _number(number_words[:end])
            if value is not None and _continues(number_words[end:]):
                return ("absolute", value)
    return None


_TITLE_NAVIGATION_CUES = (
    "let us have a look at",
    "have a look at",
    "let us take a look at",
    "take a look at",
    "let us look at",
    "look at",
    "let us discuss",
    "discuss",
    "let us move on to",
    "now move on to",
    "move on to",
    "let us go to",
    "let us head to",
    "head to",
    "let us turn to",
    "let us jump to",
    "let us switch to",
    "let us shift to",
    "let us move over to",
    "let us move to",
    "move to",
    "go to",
    "can we go to",
    "could we go to",
    "can we move to",
    "could we move to",
    "can you take me to",
    "could you take me to",
    "can you show me",
    "could you show me",
    "navigate to",
    "jump to",
    "switch to",
    "turn to",
    "show me",
    "take me to",
)
_TITLE_SUFFIX_WORDS = frozenset(
    {"slide", "page", "section", "topic", "evaluation", "analysis", "overview", "summary"}
)
_TITLE_DEFERRED_WORDS = frozenset(
    {"after", "before", "later", "once", "when", "until", "while", "then", "eventually"}
)


def title_navigation_intent(text: str, titles: list[str | None]) -> int | None:
    """Resolve a clear title-directed request to one exact, locally known slide title.

    Titles are compared as whole normalized token sequences. If multiple slides share
    the matched title, or the speech matches more than one equally long title, abstain.
    """
    normalized = unicodedata.normalize("NFKC", text).casefold().strip()
    if any(char in normalized for char in '"“”‘’«»'):
        return None
    tokens = _tokens(normalized)
    if not tokens or _HEDGES.intersection(tokens):
        return None
    if any(tokens[index : index + 2] == ["i", "mean"] for index in range(len(tokens) - 1)):
        return None
    phrase = " ".join(tokens)
    if any(char in normalized for char in "?？") and not re.match(
        r"(?:(?:ok|okay|alright|so|and|now|um|uh|yeah|well) )*(?:please )?"
        r"(?:can|could|would|will) (?:you|we) ",
        phrase,
    ):
        return None
    lead_in = re.match(
        r"(?:(?:ok|okay|alright|right|so|and|now|then|um|uh|yeah|well) )*"
        r"(?:please )?(?:let us |can you |could you |can we |could we |now )?",
        phrase,
    )
    if lead_in and lead_in.end():
        phrase = phrase[lead_in.end() :]
        tokens = phrase.split()
    cue_end = next(
        (
            len(_tokens(cue))
            for cue in _TITLE_NAVIGATION_CUES
            if phrase.startswith(cue + " ") or phrase == cue
        ),
        0,
    )
    if not cue_end:
        return None
    requested = tokens[cue_end:]
    while requested and requested[0] in {"the", "a", "an"}:
        requested = requested[1:]
    matches: list[tuple[int, int]] = []
    for index, title in enumerate(titles):
        if not title:
            continue
        title_tokens = _tokens(title)
        if (
            title_tokens
            and len(requested) >= len(title_tokens)
            and requested[: len(title_tokens)] == title_tokens
        ):
            suffix = requested[len(title_tokens) :]
            while suffix and suffix[0] in _TITLE_SUFFIX_WORDS:
                suffix = suffix[1:]
            if _TITLE_DEFERRED_WORDS.intersection(suffix):
                continue
            if suffix and not _safe_continuation(suffix):
                continue
            matches.append((len(title_tokens), index))
    if not matches:
        return None
    longest = max(length for length, _ in matches)
    winners = [index for length, index in matches if length == longest]
    return winners[0] if len(winners) == 1 else None


def _continues(rest: list[str]) -> bool:
    """What follows a command is talk that carries on, or another command right after it."""
    return _safe_continuation(rest) or (
        bool(rest) and navigation_intent(" ".join(rest)) is not None and not _HEDGES & set(rest)
    )


# Zoom, highlight and zoom-out commands are handled like slide navigation (#286): the command
# opens the sentence (after small lead-ins such as "okay so"), and what follows must be a safe
# continuation ("...and here you can see", "...because"), never "if", "not", "or",
# "actually"... Questions and quotes defer to the contextual decision. Each action has its
# own words; the words between the verb and the continuation name the item.
_REGION_COMMANDS = (
    (
        "zoom_region",
        _COMMAND_LEAD
        + r"(?:zoom (?:back )?(?:in )?(?:into|in on|on|onto|to)|zoom in|focus on|enlarge"
        r"|magnify|blow up|take a closer look at|look closer at)\b ?",
    ),
    (
        "highlight_region",
        _COMMAND_LEAD + r"(?:highlight|emphasize|emphasise|mark|point out|underline)\b ?",
    ),
)
# Words that end the item's name and start the rest of the sentence.
_ITEM_END = frozenset(
    ["and", "as", "because", "since", "so", "then", "where", "which", "while", "please", "now"]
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
    """A zoom/highlight command opening the sentence and the words naming its object.

    Like slide navigation (#286): what follows the item's name must be a safe continuation;
    questions, negations, hedges and corrections defer to the server's contextual decision.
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
        end = next((i for i, word in enumerate(rest) if word in _ITEM_END), len(rest))
        named, tail = rest[:end], rest[end:]
        if _HEDGES.intersection(named) or not _safe_continuation(tail):
            return None
        return tool, frozenset(word_stem(w) for w in named if w not in _FILLER)
    return None


def word_stem(word: str) -> str:
    """A tiny plural/unit fold so "numbers" names "number" and "million" names "M"."""
    if word in _UNITS:
        return _UNITS[word]
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def action_words(*texts: str) -> frozenset[str]:
    return frozenset(word_stem(w) for text in texts for w in _tokens(text) if w not in _FILLER)


_RESET_COMMAND = _COMMAND_LEAD + (
    r"(?:(?:remove|clear|hide|undo|turn off|get rid of) (?:the |that |this )?"
    r"(?:highlight|highlighting|zoom|focus)|unhighlight|zoom (?:back )?out|unzoom"
    r"|(?:go )?back to the (?:full|whole|entire) (?:slide|page|view)"
    r"|show (?:me |us )?the (?:full|whole|entire) (?:slide|page)"
    r"|reset (?:the )?(?:view|zoom|slide))\b"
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
    """A request to show the whole slide again ("remove the highlight", "zoom out"), handled
    like slide navigation (#286): the command opens the sentence and the rest is a safe
    continuation."""
    normalized = unicodedata.normalize("NFKC", text).casefold().strip()
    if any(char in normalized for char in '?？"“”«»'):
        return False
    phrase = " ".join(_tokens(normalized))
    match = re.match(_RESET_COMMAND, phrase)
    return match is not None and _safe_continuation(phrase[match.end() :].split())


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


_TENS = {
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}


def spoken_numbers(words: list[str]) -> frozenset[str]:
    """Numbers said as words, as digits: "eighty eight" -> "88", "fourteen" -> "14"."""
    found: set[str] = set()
    for index, word in enumerate(words):
        if word in _TENS:
            nxt = words[index + 1] if index + 1 < len(words) else ""
            unit = _CARDINALS.get(nxt)
            found.add(str(_TENS[word] + (unit if unit is not None and 1 <= unit <= 9 else 0)))
        elif word in _CARDINALS and _CARDINALS[word] >= 10:
            found.add(str(_CARDINALS[word]))
    return frozenset(found)


def resolve_item(
    named: frozenset[str],
    items: list[tuple[str, str]],
    spoken_text: str = "",
) -> tuple[int | None, str]:
    """Which saved item the spoken words name, or None with a reason (#286).

    Each item is (purpose, text it shows). A spoken word scores 1 / how many items contain it
    (2x for numbers, including numbers said as words), and a close match for a
    speech-to-text slip scores 0.8 of that. Only a clear winner is returned; anything else
    defers to the contextual decision.
    """
    import difflib

    if not items:
        return None, "no_saved_action"
    vocab = [action_words(purpose, shown) for purpose, shown in items]
    spoken = set(named) | spoken_numbers(_tokens(spoken_text))
    everything = sorted(set().union(*vocab))

    def holders(word: str) -> list[int]:
        exact = [i for i, words in enumerate(vocab) if word in words]
        if exact or len(word) < 4 or word[:1].isdigit():
            return exact
        close = set(difflib.get_close_matches(word, everything, n=3, cutoff=0.85))
        return [i for i, words in enumerate(vocab) if close & words]

    scores = [0.0] * len(items)
    for word in spoken:
        found = holders(word)
        if not found:
            continue
        exact = all(word in vocab[i] for i in found)
        value = (2.0 if word[:1].isdigit() else 1.0) / len(found) * (1.0 if exact else 0.8)
        for i in found:
            scores[i] += value
    ranked = sorted(range(len(items)), key=lambda i: scores[i], reverse=True)
    best = ranked[0]
    if scores[best] == 0:
        return None, "no_matching_words"
    if len(ranked) > 1 and scores[best] - scores[ranked[1]] < 1e-6:
        return None, "ambiguous"
    return best, "matched"
