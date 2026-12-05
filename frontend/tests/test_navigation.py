import pytest

from buddy_desktop.navigation import navigation_intent


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("Go to slide 8", ("absolute", 8)),
        ("Let's go back to slide one", ("absolute", 1)),
        ("Let's go back to the first slide", ("absolute", 1)),
        ("Please move to the twenty first slide", ("absolute", 21)),
        ("Go to slide 7 where we explain the results", ("absolute", 7)),
        ("Let's go to the next slide", ("relative", 1)),
        ("Please switch to the previous page", ("relative", -1)),
        ("Go back one slide", ("relative", -1)),
        ("Do not go to slide 8", None),
        ("If we go to slide 8, we lose context", None),
        ("Go to slide 8 if there is time", None),
        ("Let's go to slide 8, actually stay here", None),
        ("Should we go to slide 8?", None),
        ('She said "go to slide 8"', None),
        ("We previously saw slide 8", None),
    ],
)
def test_local_navigation_is_conservative(phrase, expected):
    assert navigation_intent(phrase) == expected


def test_spoken_figures_and_shown_figures():
    from buddy_desktop.navigation import shows_figure, spoken_figures

    assert spoken_figures("Revenue came in at 48 million") == (("48", "m"),)
    assert spoken_figures("we grew to 48.5 million") == (("48.5", "m"),)
    assert spoken_figures("1,200 users joined") == (("1200", None),)
    assert spoken_figures("we have 3 offices") == ()
    assert spoken_figures("was it 48 million?") == ()
    assert spoken_figures("not 48 million") == ()
    assert shows_figure("Revenue $48M", ("48", "m"))
    assert shows_figure("48 million", ("48", "m"))
    assert not shows_figure("Revenue $48.5M", ("48", "m"))
    assert shows_figure("1,200 users", ("1200", None))


@pytest.mark.parametrize(
    "phrase",
    [
        "Let's have a look at the Cost slide",
        "Let's discuss cost evaluation",
        "Let's now move on to Market Opportunity",
        "Okay, can we go to the Market Opportunity slide",
        "Could you take me to Cost",
        "Could we move to Market Opportunity",
        "Could you show me Market Opportunity",
    ],
)
def test_title_navigation_matches_exact_title_after_clear_request(phrase):
    from buddy_desktop.navigation import title_navigation_intent

    assert title_navigation_intent(phrase, ["Executive Summary", "Cost", "Market Opportunity"]) == (
        1 if "cost" in phrase.casefold() else 2
    )


@pytest.mark.parametrize(
    "phrase",
    [
        "Cost is one of our key topics",
        "We'll discuss Cost later",
        "Do not go to Cost",
        "Let's discuss Cost, actually stay here",
        "Let's discuss Cost, I mean Market Opportunity",
        'She said "go to Cost"',
    ],
)
def test_title_navigation_abstains_without_clear_unrevised_request(phrase):
    from buddy_desktop.navigation import title_navigation_intent

    assert title_navigation_intent(phrase, ["Cost"]) is None


def test_title_navigation_abstains_for_duplicate_titles_and_prefers_longest_match():
    from buddy_desktop.navigation import title_navigation_intent

    assert title_navigation_intent("Go to Cost", ["Cost", "Cost"]) is None
    assert title_navigation_intent("Go to Cost Evaluation", ["Cost", "Cost Evaluation"]) == 1


@pytest.mark.parametrize(
    "phrase",
    [
        "Go to Cost after we finish this slide",
        "Go to Cost?",
        "We'll look at Cost later",
    ],
)
def test_title_navigation_rejects_deferred_or_ambiguous_requests(phrase):
    from buddy_desktop.navigation import title_navigation_intent

    assert title_navigation_intent(phrase, ["Cost"]) is None


def test_title_navigation_allows_polite_question_and_title_descriptor():
    from buddy_desktop.navigation import title_navigation_intent

    assert title_navigation_intent("Could we go to Cost?", ["Cost"]) == 0
    assert title_navigation_intent("Let's move on to Cost evaluation", ["Cost"]) == 0


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Let's move on.", ("relative", 1)),
        ("Okay, next.", ("relative", 1)),
        ("Next, please.", ("relative", 1)),
        ("Moving on.", ("relative", 1)),
        ("Go back a slide.", ("relative", -1)),
        ("Back one slide.", ("relative", -1)),
        ("Moving on to costs.", None),  # Names a topic: contextual decision.
        ("Next year we hire 20.", None),
        ("Next, our customers.", None),
        ("Don't move on yet.", None),
        ("Next?", None),
    ],
)
def test_short_whole_sentence_moves_are_local(text, expected):
    # #243: the short forms the server model handled least reliably.
    from buddy_desktop.navigation import navigation_intent

    assert navigation_intent(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Lead-ins presenters actually say before a command (#288).
        ("Okay, next slide.", ("relative", 1)),
        ("Um, next slide.", ("relative", 1)),
        ("So let's move to the next slide.", ("relative", 1)),
        ("Now the next slide.", ("relative", 1)),
        ("On to the next slide.", ("relative", 1)),
        ("Can we go to the next slide?", ("relative", 1)),
        ("Okay, previous slide.", ("relative", -1)),
        ("Go back.", ("relative", -1)),
        ("Okay, go to slide seven.", ("absolute", 7)),
        ("Slide seven.", ("absolute", 7)),
        # The same command twice in one recognized sentence moves at once.
        ("Next slide next slide", ("relative", 1)),
        # Places in the deck.
        ("Let's go to the last slide.", ("last", 0)),
        ("Go to the very last slide.", ("last", 0)),
        ("Final slide.", ("last", 0)),
        ("Jump to the middle slide.", ("middle", 0)),
        ("Let's go to the middle of the deck.", ("middle", 0)),
        ("Go to the first slide.", ("absolute", 1)),
        # Still the contextual decision's call.
        ("Should we go to the next slide?", None),
        ("Next slide?", None),
        ("The next slide shows revenue.", None),
        ("The last slide was about costs.", None),
        ("Go to the last slide or the first.", None),
        ("Slide seven shows the risks.", None),
        ("Next slide if we have time.", None),
    ],
)
def test_navigation_accepts_lead_ins_and_places_in_the_deck(text, expected):
    assert navigation_intent(text) == expected
