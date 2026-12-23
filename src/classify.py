"""Deterministic multi-category classification and region attribution.

Each story gets one primary category plus any secondary categories whose
contextual phrases match (title matches weigh double). Phrases are
multi-word/contextual by design: generic words such as "funding", "military",
"government", "launch" or "research" alone never classify a story, so
technology-finance and defence coverage always requires a technology signal.
"""

from __future__ import annotations

import re

from .config import _keyword_regex

# category -> {phrase: weight}
CATEGORY_KEYWORDS: dict[str, dict[str, int]] = {
    "artificial-intelligence": {
        "artificial intelligence": 3,
        "ai model": 3,
        "large language model": 3,
        "generative ai": 3,
        "ai agent": 3,
        "reasoning model": 3,
        "llm": 2,
        "machine learning": 2,
        "deep learning": 2,
        "multimodal": 2,
        "chatbot": 2,
        "computer vision": 2,
        "neural network": 2,
        "model weights": 2,
        "openai": 2,
        "anthropic": 2,
        "deepseek": 2,
        "qwen": 2,
        "mistral": 2,
        "gemini": 2,
        "chatgpt": 2,
    },
    "defence-technology": {
        "military drone": 3,
        "defence drone": 3,
        "defense drone": 3,
        "missile defense": 3,
        "missile defence": 3,
        "hypersonic weapon": 3,
        "autonomous weapon": 3,
        "counter-drone": 3,
        "naval drone": 3,
        "drone swarm": 3,
        "electronic warfare": 3,
        "directed energy": 2,
        "stealth aircraft": 2,
        "fighter jet": 2,
        "warship": 2,
        "defense contract": 2,
        "defence contract": 2,
        "military satellite": 2,
        "drone": 1,
        "missile": 2,
        "hypersonic": 2,
    },
    "technology-finance": {
        "chipmaker earnings": 3,
        "semiconductor earnings": 3,
        "tech earnings": 2,
        "technology earnings": 2,
        "chip stocks": 2,
        "semiconductor shares": 2,
        "data center stocks": 2,
        "tech ipo": 3,
        "technology ipo": 3,
        "ai startup funding": 3,
        "fintech funding": 3,
    },
    "venture-capital-startups": {
        "startup funding": 3,
        "venture capital": 2,
        "series a": 3,
        "series b": 3,
        "series c": 3,
        "seed funding": 2,
        "unicorn startup": 2,
        "startup acquisition": 3,
        "tech acquisition": 3,
        "startup raises": 2,
    },
    "semiconductors-hardware": {
        "semiconductor": 3,
        "chipmaker": 2,
        "gpu": 3,
        "ai accelerator": 3,
        "processor": 2,
        "foundry": 2,
        "wafer fab": 3,
        "chip fabrication": 3,
        "graphics card": 2,
        "server chip": 2,
        "hbm memory": 3,
        "memory chip": 2,
        "lithography": 3,
        "chip shortage": 2,
    },
    "cybersecurity-privacy": {
        "cybersecurity": 3,
        "ransomware": 3,
        "data breach": 3,
        "zero-day": 3,
        "malware": 3,
        "spyware": 3,
        "phishing": 2,
        "vulnerability": 2,
        "encryption": 2,
        "privacy violation": 3,
        "digital privacy": 2,
    },
    "robotics-automation": {
        "robotics": 3,
        "robot": 2,
        "humanoid robot": 3,
        "industrial robot": 3,
        "warehouse automation": 3,
        "factory automation": 3,
        "surgical robot": 3,
        "inspection robot": 2,
        "delivery drone": 2,
        "industrial automation": 2,
    },
    "geopolitics-policy": {
        "export controls": 3,
        "chip ban": 3,
        "semiconductor sanctions": 3,
        "technology sanctions": 3,
        "ai regulation": 3,
        "antitrust": 2,
        "tech regulation": 2,
        "digital sovereignty": 3,
        "chip restrictions": 2,
    },
    "space-aerospace": {
        "rocket launch": 3,
        "space station": 3,
        "lunar mission": 3,
        "mars mission": 3,
        "reusable rocket": 3,
        "spacecraft": 3,
        "satellite constellation": 3,
        "satellite": 2,
        "astronaut": 2,
        "orbital": 2,
        "spacex": 2,
    },
    "quantum-computing": {
        "quantum computing": 4,
        "quantum computer": 3,
        "qubit": 3,
        "quantum entanglement": 2,
        "quantum supremacy": 3,
        "quantum": 2,
    },
    "fintech-blockchain": {
        "blockchain": 3,
        "stablecoin": 3,
        "digital banking": 3,
        "neobank": 3,
        "open banking": 3,
        "cbdc": 3,
        "central bank digital currency": 3,
        "tokenization": 3,
        "digital payments": 2,
        "payment platform": 2,
        "cryptocurrency": 2,
    },
    "biotechnology-medtech": {
        "gene editing": 3,
        "crispr": 3,
        "gene therapy": 3,
        "mrna vaccine": 3,
        "clinical trial": 2,
        "medical device": 3,
        "genome sequencing": 3,
        "protein folding": 2,
        "drug discovery": 2,
        "biotech": 2,
        "surgical robot": 2,
    },
    "energy-storage": {
        "fusion energy": 3,
        "nuclear fusion": 3,
        "solid-state battery": 3,
        "battery plant": 3,
        "grid-scale storage": 3,
        "energy storage": 3,
        "perovskite solar": 3,
        "solar cell": 2,
        "hydrogen fuel": 3,
        "small modular reactor": 3,
        "electric grid": 2,
    },
    "electric-vehicles-transport": {
        "electric vehicle": 3,
        "ev battery": 3,
        "autonomous vehicle": 3,
        "self-driving": 3,
        "flying taxi": 3,
        "electric aircraft": 3,
        "charging network": 3,
    },
    "telecommunications": {
        "5g": 3,
        "6g": 3,
        "fiber broadband": 3,
        "submarine cable": 3,
        "satellite broadband": 3,
        "open ran": 3,
        "telecommunications": 2,
        "network infrastructure": 2,
        "broadband": 2,
        "data center": 2,
        "spectrum auction": 2,
    },
    "software-developer-tools": {
        "open source": 2,
        "programming language": 3,
        "developer tool": 3,
        "linux kernel": 3,
        "compiler": 3,
        "devops": 3,
        "kubernetes": 3,
        "coding assistant": 3,
        "api platform": 2,
    },
    "consumer-electronics": {
        "smartphone": 2,
        "iphone": 2,
        "foldable phone": 3,
        "smart glasses": 3,
        "smartwatch": 3,
        "wearable": 2,
        "laptop": 2,
        "earbuds": 2,
        "consumer electronics": 3,
    },
    "gaming": {
        "gaming": 2,
        "video game": 3,
        "game engine": 3,
        "playstation": 2,
        "xbox": 2,
        "nintendo": 2,
        "esports": 3,
        "game studio": 2,
    },
    "scientific-research": {
        "exoplanet": 3,
        "particle accelerator": 3,
        "telescope": 2,
        "protein folding": 2,
        "supercomputer": 3,
        "fusion ignition": 3,
        "materials science": 2,
        "climate model": 2,
    },
    "agriculture-manufacturing-education": {
        "precision agriculture": 3,
        "agritech": 3,
        "vertical farming": 3,
        "smart farming": 3,
        "additive manufacturing": 3,
        "3d printing": 2,
        "smart factory": 3,
        "edtech": 3,
        "ai tutoring": 3,
        "adaptive learning": 2,
        "classroom technology": 3,
    },
}

_CATEGORY_PATTERNS: dict[str, list[tuple[re.Pattern[str], int]]] = {
    category: [(_keyword_regex(phrase), weight) for phrase, weight in phrases.items()]
    for category, phrases in CATEGORY_KEYWORDS.items()
}

FALLBACK_CATEGORY = "other-technology"


# Publisher-context hints: a reputable vertical publisher's story belongs to
# its section even when the headline uses none of our exact phrases. The hint
# bonus (+5) is weaker than a strong title phrase, so content still wins.
_SOURCE_CATEGORY_HINTS: list[tuple[tuple[str, ...], str]] = [
    (("defense news", "breaking defense", "defensescoop"), "defence-technology"),
    (("pymnts", "banking dive", "the block"), "fintech-blockchain"),
    (("stat", "gen", "genengnews", "genetic engineering"), "biotechnology-medtech"),
    (
        ("utility dive", "energy-storage.news", "pv tech", "canary media"),
        "energy-storage",
    ),
    (("light reading",), "telecommunications"),
    (("science news", "new scientist", "quanta magazine"), "scientific-research"),
    (
        ("ee times", "servethehome", "semianalysis", "chips and cheese"),
        "semiconductors-hardware",
    ),
    (
        ("github", "kubernetes", "new stack", "thenewstack", "devops"),
        "software-developer-tools",
    ),
    (("polygon", "eurogamer", "gamesindustry"), "gaming"),
    (("agfundernews",), "agriculture-manufacturing-education"),
    (("roboticstomorrow", "robothub"), "robotics-automation"),
    (("spacenews", "space news", "nasa"), "space-aerospace"),
    (("quantum insider",), "quantum-computing"),
    (("crunchbase",), "venture-capital-startups"),
]


def classify_story(
    title: str, summary: str = "", source: str = ""
) -> tuple[str, list[str]]:
    """Return (primary_category, secondary_categories).

    A phrase counts once per field; title matches weigh double. Stories with
    no category signal are "other-technology" (they can still be scored and
    published on keyword significance, e.g. a breakout unknown-domain story).
    """
    title_lower = (title or "").lower()
    summary_lower = (summary or "").lower()
    scores: dict[str, int] = {}
    for category, patterns in _CATEGORY_PATTERNS.items():
        score = 0
        for pattern, weight in patterns:
            if pattern.search(title_lower):
                score += weight * 2
            elif pattern.search(summary_lower):
                score += weight
        if score > 0:
            scores[category] = score
    source_lower = (source or "").lower()
    for markers, category in _SOURCE_CATEGORY_HINTS:
        if any(
            re.search(rf"\b{re.escape(marker)}\b", source_lower) for marker in markers
        ):
            scores[category] = scores.get(category, 0) + 5
            break
    if not scores:
        return FALLBACK_CATEGORY, []
    ranked = sorted(scores, key=lambda c: -scores[c])  # stable: dict order breaks ties
    return ranked[0], ranked[1:]


# Region attribution: source/link markers first, then title company markers.
_REGION_SOURCE_RULES: list[tuple[str, tuple[str, ...]]] = [
    (
        "China",
        (
            "technode",
            "pandaily",
            "scmp",
            "south china morning",
            "baidu",
            "deepseek.com",
        ),
    ),
    ("Japan", ("japantimes", "japan times", "japan today", "sakana")),
    ("South Korea", ("korea herald", "korea joongang", "yonhap")),
    ("India", ("indian express", "inc42", "yourstory", "hindu", "times of india")),
    (
        "Southeast Asia",
        (
            "tech in asia",
            "e27",
            "vulcan post",
            "asia times",
            "dealstreetasia",
            "channel newsasia",
        ),
    ),
    ("Middle East", ("wamda", "arab news", "gulf news", "khaleej")),
    ("Africa", ("techcabal", "disrupt africa", "weetracker", "condia")),
    ("Latin America", ("latamlist", "contxto", "el economista")),
    ("Canada", ("betakit", "itworldcanada")),
    ("Australia & Oceania", ("smartcompany", "startup daily")),
    ("United Kingdom", ("bbc", "theregister", "the register", "gov.uk", "uk dsit")),
    ("Europe", ("heise", "euronews", "tech.eu", "thenextweb", "tnw")),
    ("Global (model discovery)", ("hugging face", "openrouter")),
    (
        "United States",
        (
            "arstechnica",
            "the verge",
            "techcrunch",
            "wired",
            "engadget",
            "cnet",
            "zdnet",
            "bleepingcomputer",
            "krebsonsecurity",
            "darkreading",
            "nasa.gov",
            "darpa",
            "9to5",
            "android authority",
            "macrumors",
            "gsmarena",
        ),
    ),
]
_REGION_TITLE_RULES: list[tuple[str, tuple[str, ...]]] = [
    (
        "China",
        (
            "deepseek",
            "qwen",
            "baidu",
            "bytedance",
            "doubao",
            "huawei",
            "xiaomi",
            "tencent",
            "alibaba",
            "smic",
            "moonshot",
            "minimax",
            "stepfun",
        ),
    ),
    ("South Korea", ("samsung", "sk hynix", "exaone", "upstage")),
    ("Japan", ("sakana", "rakuten", "fujitsu", "softbank")),
    ("India", ("sarvam", "bharatgen")),
    ("Middle East", ("falcon llm", "technology innovation institute", "g42")),
    (
        "Europe",
        (
            "mistral",
            "aleph alpha",
            "kyutai",
            "asml",
            "arm holdings",
            "black forest labs",
        ),
    ),
    ("Canada", ("cohere",)),
]
FALLBACK_REGION = "Global / unspecified"


def classify_region(
    source: str = "", title: str = "", link: str = "", summary: str = ""
) -> str:
    source_blob = f"{source} {link}".lower()
    for region, markers in _REGION_SOURCE_RULES:
        if any(marker in source_blob for marker in markers):
            return region
    title_blob = f"{title} {summary}".lower()
    for region, markers in _REGION_TITLE_RULES:
        if any(marker in title_blob for marker in markers):
            return region
    return FALLBACK_REGION
