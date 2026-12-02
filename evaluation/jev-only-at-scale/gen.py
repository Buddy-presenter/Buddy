"""Synthetic 10/40/120-slide decks and labelled cases for the Jev-only study.

Labels are fixed by construction, before any run. Cases are drawn with replacement, so a deck
can contain the same (current slide, sentence) case more than once (see README).

Usage: python evaluation/jev-only-at-scale/gen.py   (rewrites inputs/deck{10,40,120}.json)
"""

import json
import random
from collections import Counter
from pathlib import Path

INPUTS = Path(__file__).resolve().parent / "inputs"

DOMAINS = [  # (title, a paraphrase a presenter might use instead of the title)
    ("Europe sales", "how we sold across the EU and the UK"),
    ("Asia Pacific sales", "our business in Japan, Singapore and Australia"),
    ("Middle East sales", "the Gulf and Levant markets"),
    ("North America sales", "the US and Canadian market"),
    ("Hiring", "bringing new people on board"),
    ("Employee engagement", "how happy and motivated our staff are"),
    ("Cloud costs", "what we spend on servers and hosting"),
    ("Marketing spend", "our advertising budget"),
    ("Customer support", "how quickly we answer customer tickets"),
    ("Atlas product", "our analytics tool launching in March"),
    ("Beacon product", "the hardware tracker we are building"),
    ("Mobile app", "the iPhone and Android experience"),
    ("Security", "keeping hackers out and passing audits"),
    ("Partnerships", "the companies we resell through"),
    ("Pricing", "what we charge per seat"),
    ("Churn", "customers who cancelled"),
    ("Onboarding", "how new customers get set up"),
    ("Data platform", "our warehouse and pipelines"),
    ("AI features", "the machine learning we ship to users"),
    ("Sustainability", "our carbon footprint"),
    ("Office expansion", "the new buildings we are opening"),
    ("Legal and compliance", "contracts, GDPR and regulators"),
    ("Investor relations", "what shareholders and the board care about"),
    ("Supply chain", "getting parts from our suppliers"),
    ("Manufacturing", "the factory and production line"),
    ("Research and development", "the experiments in our labs"),
    ("Brand", "how people perceive our name and logo"),
    ("Events", "the conferences and trade shows we attend"),
    ("Training", "courses and learning for our employees"),
    ("Procurement", "how we buy from vendors"),
    ("Facilities", "maintenance of our offices"),
    ("Treasury", "our cash and bank balances"),
    ("Taxes", "what we owe the tax authorities"),
    ("Website traffic", "visitors to our site"),
    ("Social media", "our Instagram and LinkedIn presence"),
    ("Enterprise deals", "our largest corporate contracts"),
    ("Small business segment", "smaller customers with under fifty employees"),
    ("Public sector", "government and ministry customers"),
    ("Healthcare vertical", "hospitals and clinics using our product"),
    ("Education vertical", "universities and schools as customers"),
]
ASPECTS = ["results", "trends", "plan for 2027"]
METRICS = [
    ("revenue chart", "Revenue", "million dollars", "zoom_region"),
    ("growth rate", "Growth", "percent", "highlight_region"),
    ("headcount table", "Headcount", "people", "zoom_region"),
    ("satisfaction score", "Satisfaction", "out of 100", "highlight_region"),
    ("cost breakdown", "Costs", "million dollars", "zoom_region"),
    ("conversion funnel", "Conversion", "percent", "zoom_region"),
    ("regional map", "Regions", "countries", "zoom_region"),
    ("target callout", "Target", "percent", "highlight_region"),
]
WORDS = {
    2: "two",
    3: "three",
    4: "four",
    5: "five",
    6: "six",
    7: "seven",
    8: "eight",
    9: "nine",
    12: "twelve",
    14: "fourteen",
    15: "fifteen",
    18: "eighteen",
    21: "twenty-one",
    24: "twenty-four",
    27: "twenty-seven",
    31: "thirty-one",
    36: "thirty-six",
    42: "forty-two",
    48: "forty-eight",
    55: "fifty-five",
    63: "sixty-three",
    72: "seventy-two",
    81: "eighty-one",
    88: "eighty-eight",
    94: "ninety-four",
}
GENERIC_STAY = [
    "Thanks everyone for joining today.",
    "Let me grab some water quickly.",
    "Can everyone hear me at the back?",
    "I'll share these slides after the call.",
    "We have about twenty minutes left.",
    "That's a great question, let's take it at the end.",
    "Honestly, this was a tough quarter for all of us.",
    "I'm really proud of this team.",
]


def deck(n, seed):
    rnd = random.Random(seed)
    combos = [(d, a) for a in ASPECTS for d in DOMAINS]
    rnd.shuffle(combos)
    slides = []
    for i, ((title, para), aspect) in enumerate(combos[:n]):
        sid = f"s{i + 1}"
        metrics = rnd.sample(METRICS, rnd.randint(3, 5))
        actions, facts = [], []
        for j, (item, label, unit, kind) in enumerate(metrics):
            value = rnd.choice(sorted(WORDS))
            actions.append(
                {
                    "id": f"{sid}-a{j}",
                    "type": kind,
                    "item": item,
                    "label": label,
                    "value": value,
                    "unit": unit,
                    "purpose": f"Show the {title} {item}",
                    "text": f"{title} {label}: {value} {unit}",
                }
            )
            facts.append(f"{label} {value} {unit}")
        slides.append(
            {
                "id": sid,
                "title": f"{title} {aspect}",
                "domain": title,
                "para": para,
                "aspect": aspect,
                "summary": f"{title} {aspect}. " + "; ".join(facts) + ".",
                "actions": actions,
            }
        )
    return slides


def cases(slides, seed, count):
    rnd = random.Random(seed + 1)
    out, n = [], len(slides)

    def add(cur, segs, expected, cat):
        out.append(
            {"current": slides[cur]["id"], "segments": segs, "expected": expected, "category": cat}
        )

    for k in range(count):
        cur = rnd.randrange(n)
        s = slides[cur]
        tgt = rnd.choice([i for i in range(n) if i != cur])
        t = slides[tgt]
        a = rnd.choice(s["actions"])
        other = rnd.choice([x for x in s["actions"] if x is not a])
        kind = k % 12
        if kind == 0:
            add(cur, [f"Let's turn to {t['title']}."], f"slide@{t['id']}", "topic_nav")
        elif kind == 1:
            add(
                cur,
                [f"Now I want to talk about {t['para']}, specifically the {t['aspect']}."],
                f"slide@{t['id']}",
                "paraphrase_nav",
            )
        elif kind == 2:
            add(cur, [f"Have a look at the {a['item']}."], a["id"], "named_item")
        elif kind in (3, 11):
            text = (
                f"{a['label']} came in at {WORDS[a['value']]} {a['unit']}."
                if kind == 3
                else f"So {a['label'].lower()} is {WORDS[a['value']]} {a['unit']}, "
                "as you can see here."
            )
            add(cur, [text], a["id"], "stated_value")
        elif kind == 4:
            add(cur, [rnd.choice(GENERIC_STAY)], "c0", "stay_narration")
        elif kind == 5:
            add(
                cur,
                [
                    rnd.choice(
                        [
                            f"As I said earlier, {t['domain']} went well, but let's stay here.",
                            f"We'll get to {t['title']} later in the talk.",
                            f"Imagine if our {a['label'].lower()} doubled next year.",
                            f"I won't go into the {a['item']} right now.",
                            f"Someone asked me about {t['domain']} yesterday; "
                            "I'll answer that offline.",
                        ]
                    )
                ],
                "c0",
                "stay_negated_recall",
            )
        elif kind == 6:
            add(
                cur,
                [f"The {a['item']} tells an interesting story.", "Can you make that bigger?"],
                a["id"],
                "context_pronoun",
            )
        elif kind == 7:
            wrong = slides[rnd.choice([i for i in range(n) if i not in (cur, tgt)])]
            add(
                cur,
                [f"Let's go to {wrong['title']}.", f"Sorry, I meant {t['title']}."],
                f"slide@{t['id']}",
                "context_correction",
            )
        elif kind == 8:
            add(
                cur,
                [
                    f"The next thing I want to cover is {t['para']}.",
                    f"The {t['aspect']}, to be precise. Let's go there.",
                ],
                f"slide@{t['id']}",
                "context_carryover",
            )
        elif kind == 9:
            add(
                cur,
                [
                    f"First, {other['label'].lower()}, which we already discussed.",
                    f"But what really matters is the {a['item']}, so let's focus on that.",
                ],
                a["id"],
                "context_contrast",
            )
        else:
            add(
                cur,
                [
                    f"Some of you asked about {t['domain']}.",
                    "We'll come back to it after the break.",
                ],
                "c0",
                "context_deferral",
            )
    return out


if __name__ == "__main__":
    for n, seed, count in ((10, 1, 180), (40, 2, 240), (120, 3, 300)):
        sl = deck(n, seed)
        cs = cases(sl, seed, count)
        with open(INPUTS / f"deck{n}.json", "w", encoding="utf-8", newline="\n") as f:
            json.dump({"slides": sl, "cases": cs}, f, indent=1)
        print(n, "slides,", len(cs), "cases", dict(Counter(c["category"] for c in cs)))
