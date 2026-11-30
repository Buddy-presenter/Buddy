"""Guards for acting on an unfinished sentence (#270 continuous listening).

Buddy may act while the presenter is still mid-sentence. Some sentences only show their real
meaning at the end: a question ("What do you think our NPS is…?"), a preview ("Costs will be
covered on the next slide, so hold that thought"), a hedge ("We'll go to the next slide in a
minute", "I won't zoom into the goals") or a recollection ("As I said earlier, we hired
fourteen people"). When the words so far look like one of these, Buddy waits for the finished
sentence before acting on it. A guard never blocks an action outright: the finished sentence is
still decided normally, so a false trigger only costs a moment of delay.
"""

import re

_ACTION_VERBS = (
    r"(?:highlight|zoom|show|go|move|jump|switch|enlarge|open|bring|put|display|focus|"
    r"turn|skip|return|take|mark|point|circle|make|blow|pull|flip|head)"
)
_PRONOUNS = (
    r"(?:you|anyone|anybody|everyone|everybody|somebody|someone|people|we|they|y'all|"
    r"you all|you guys)"
)
_AUX = r"(?:do|does|did|can|could|would|should|is|are|was|were|will|has|have|shall)"
_WH = r"(?:what|which|who|whom|whose|why|how(?: many| much| often| long)?|where|when)"
_LEAD = r"(?:^|\b(?:so|and|okay|ok|now|right|alright|well|but|um|uh)\s+)"

_QUESTION = [
    # "what do you think…", "how many new hires do you think we made", "which region do we…"
    re.compile(rf"\b{_WH}\b(?:\s+\S+){{0,5}}?\s+{_AUX}\s+{_PRONOUNS}\b"),
    # "who here…", "who has…"
    re.compile(r"\bwho\s+(?:here|has|have|else|knows|remembers)\b"),
    # "do you remember…", "can anyone guess…", "is anyone surprised…" at the start of a
    # clause, but not a request such as "can you highlight the total" or "could you zoom in".
    re.compile(rf"{_LEAD}{_AUX}\s+{_PRONOUNS}\b(?!\s+(?:please\s+)?{_ACTION_VERBS}\b)"),
    # "is our margin where it should be", "was it three pilots or four", "what would…"
    re.compile(rf"{_LEAD}(?:is|are|was|were)\s+(?:it|our|the|this|that|there)\b"),
    re.compile(rf"{_LEAD}what\s+(?:would|is|was|are|were|does|did)\b"),
    re.compile(r"\b(?:do|did)\s+you\s+(?:think|know|remember|guess|reckon|agree)\b"),
    re.compile(r"\b(?:any|other)\s+questions\b|\bguess\b|\banyone\s+know\b"),
    # Reported questions: "someone asked…", "the question was…".
    re.compile(r"\b(?:asked|the question)\b"),
]
_PREVIEW = [
    re.compile(
        r"\b(?:coming up|later on|later today|later|in a moment|in a minute|in a few minutes|"
        r"in a bit|towards the end|at the (?:very )?end|but first|before that|"
        r"hold that thought|next topic|after the \w+)\b"
    ),
    re.compile(
        r"\b(?:will|'ll|is going to|are going to|gonna)\s+(?:\w+\s+){0,3}?"
        r"(?:be covered|cover|get to|come back|come to|talk about|discuss|go through|"
        r"look at|see|show)\b"
    ),
    re.compile(r"\b(?:we|i)\s*(?:will|'ll)\b"),
]
_HEDGE = [
    re.compile(r"\b(?:not|no need|never|without)\b|n't\b"),
    # "if" makes a condition, except in polite requests ("next slide, if you would") and the
    # common "if you look at the chart…", which point at something now.
    re.compile(
        r"\bif\b(?!\s+(?:you|we)\s+(?:would|could|will|don't mind|please|look|see|check|"
        r"turn|glance)\b)"
    ),
    re.compile(
        r"\b(?:unless|maybe|perhaps|would have|could have|was going to|were going to|"
        r"wanted to)\b"
    ),
    re.compile(r"\bbefore\s+(?:we|i|you|that|moving)\b"),
]
_RECALL = [
    re.compile(
        r"\b(?:as i (?:said|mentioned|showed|noted)|as we saw|like i (?:said|mentioned)|"
        r"earlier|ago|last (?:year|quarter|month|week|time|slide)|back when|remember|"
        r"yesterday|once told|used to|quote|called it|mentioned)\b"
    ),
]


def _normalise(text: str) -> str:
    text = text.casefold().replace("’", "'")
    text = re.sub(r"[^\w' ]+", " ", text)
    return " ".join(text.split())


def wait_for_end(text: str) -> str | None:
    """Why an unfinished sentence should not be acted on yet, or None to act now.

    Returns "question", "preview", "hedge" or "recall". Only the unfinished sentence is
    checked: once it is finished, Buddy decides on it normally.
    """
    clause = _normalise(text)
    for name, patterns in (
        ("question", _QUESTION),
        ("preview", _PREVIEW),
        ("hedge", _HEDGE),
        ("recall", _RECALL),
    ):
        if any(pattern.search(clause) for pattern in patterns):
            return name
    return None
