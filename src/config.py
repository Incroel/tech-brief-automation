"""Paths, shared constants, keyword/breaking configuration, and env helpers."""

from __future__ import annotations

import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FEEDS_FILE = ROOT / "feeds.txt"
OUTPUT_DIR = ROOT / "output"
HISTORY_FILE = ROOT / "data" / "posted_history.json"
DEFAULT_GRAPH_VERSION = "v21.0"
DEFAULT_OPENROUTER_MODELS = ("openrouter/free",)
IMAGE_EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif"}
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_HTML_BYTES = 512 * 1024
TRACKING_QUERY_PARAMS = {
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
    "ref",
    "ref_src",
    "source",
}

# Keyword weights by editorial significance (1-10): major AI developments and
# security incidents outweigh generic company mentions. A keyword counts once
# per story (title beats description); overlapping phrases (e.g. "data breach"
# vs "breach") are not double-counted — see feeds._keyword_score.
KEYWORDS = {
    # Major AI developments (8-10)
    "artificial intelligence": 9,
    "generative ai": 9,
    "frontier model": 10,
    "large language model": 8,
    "reasoning model": 8,
    "ai model": 8,
    "openai": 8,
    "anthropic": 8,
    "deepmind": 8,
    "chatgpt": 7,
    "claude": 7,
    "gemini": 7,
    "gpt": 7,
    "llm": 7,
    # International AI labs and model families
    "deepseek": 9,
    "qwen": 8,
    "moonshot ai": 8,
    "moonshot": 7,
    "mistral ai": 8,
    "mistral": 7,
    "black forest labs": 8,
    "sakana ai": 8,
    "sarvam ai": 8,
    "tencent hunyuan": 8,
    "hunyuan": 7,
    "bytedance": 7,
    "doubao": 7,
    "cohere": 7,
    "kyutai": 7,
    "aleph alpha": 7,
    "minimax": 7,
    "stepfun": 7,
    "exaone": 7,
    "upstage": 7,
    "zhipu ai": 7,
    "bharatgen": 7,
    "baidu": 6,
    "tencent": 6,
    "alibaba": 6,
    "xiaomi": 4,
    "huawei": 4,
    "smic": 6,
    "sk hynix": 7,
    "asml": 7,
    # AI model-event signals (releases, capabilities, benchmarks, deployment)
    "flagship model": 10,
    "coding model": 8,
    "multimodal model": 8,
    "vision-language model": 8,
    "vision language model": 8,
    "image generation model": 8,
    "video generation model": 8,
    "audio generation model": 8,
    "open-weight model": 8,
    "foundation model": 7,
    "text-to-image": 7,
    "text-to-video": 7,
    "text-to-speech": 7,
    "open-weight": 7,
    "open weights": 7,
    "open-source model": 7,
    "small language model": 7,
    "language model": 6,
    "reasoning": 6,
    "ai inference": 6,
    "context window": 6,
    "mixture of experts": 7,
    "moe": 6,
    "state-of-the-art": 6,
    "sota": 6,
    "benchmark": 4,
    "inference": 5,
    # Broader technology coverage
    "crispr": 6,
    "mrna": 5,
    "chip ban": 6,
    "semiconductor ban": 6,
    "tech sanctions": 6,
    "unitree": 6,
    "figure ai": 7,
    "agility robotics": 7,
    # Native-language technology terms (EN posts are still written in English)
    "人工智能": 9,
    "大模型": 8,
    "芯片": 5,
    "机器人": 5,
    "量子计算": 7,
    "网络安全": 6,
    "人工知能": 9,
    "半導体": 6,
    "ロボット": 5,
    "인공지능": 9,
    "반도체": 6,
    "양자컴퓨팅": 7,
    "künstliche intelligenz": 9,
    "intelligence artificielle": 9,
    "inteligencia artificial": 9,
    "inteligência artificial": 9,
    # AI models and agents (6-8)
    "ai agent": 8,
    "ai agents": 8,
    "agentic ai": 8,
    "autonomous ai": 7,
    "multimodal": 7,
    "llama": 6,
    "machine learning": 6,
    "deep learning": 6,
    # Cybersecurity incidents (6-9)
    "ransomware": 9,
    "data breach": 9,
    "cyberattack": 9,
    "cyber attack": 9,
    "zero-day": 9,
    "zero day": 9,
    "critical vulnerability": 9,
    "breach": 7,
    "malware": 7,
    "spyware": 7,
    "botnet": 7,
    "backdoor": 7,
    "security flaw": 7,
    "exploit": 7,
    "hacked": 7,
    "vulnerability": 6,
    "phishing": 6,
    "cybersecurity": 6,
    "hacking": 6,
    # Hardware breakthroughs (5-8)
    "ai accelerator": 8,
    "ai chip": 8,
    "nvidia": 6,
    "gpu": 6,
    "semiconductor": 6,
    "quantum computing": 7,
    "quantum": 6,
    "processor": 5,
    "chip": 3,
    "gaming gpu": 4,
    # Robotics and emerging technology
    "brain-computer interface": 8,
    "humanoid robot": 7,
    "solid-state battery": 6,
    "fusion energy": 6,
    "neuralink": 5,
    "satellite internet": 5,
    "space technology": 5,
    "self-driving": 5,
    "robotics": 5,
    "robot": 4,
    "augmented reality": 4,
    "mixed reality": 4,
    "virtual reality": 3,
    "spacex": 4,
    "starlink": 4,
    # Technology industry, business and regulation (4-7)
    "ai regulation": 6,
    "antitrust": 5,
    "export controls": 5,
    "chip shortage": 5,
    "tech layoffs": 5,
    "privacy violation": 5,
    "tech monopoly": 5,
    "digital privacy": 4,
    "right to repair": 4,
    # Software and developer tools (3-6)
    "ai coding": 6,
    "coding assistant": 6,
    "open source": 5,
    "operating system": 4,
    "windows": 3,
    "software": 3,
    "api": 3,
    # Defence technology (contextual phrases; never bare "military")
    "military drone": 8,
    "defence drone": 8,
    "defense drone": 8,
    "missile defense": 8,
    "missile defence": 8,
    "hypersonic weapon": 8,
    "autonomous weapon": 9,
    "directed energy": 7,
    "counter-drone": 7,
    "naval drone": 7,
    "drone swarm": 8,
    "electronic warfare": 7,
    "stealth aircraft": 7,
    "defense contract": 6,
    "defence contract": 6,
    # Technology finance / venture (tech context required by phrasing)
    "chipmaker earnings": 6,
    "semiconductor earnings": 6,
    "tech earnings": 5,
    "technology earnings": 5,
    "ai startup funding": 6,
    "fintech funding": 6,
    "startup funding": 5,
    "venture capital": 5,
    "series a funding": 5,
    "series b funding": 6,
    "series c funding": 6,
    "tech acquisition": 6,
    "chip stocks": 5,
    "semiconductor shares": 5,
    "data center stocks": 5,
    # FinTech / blockchain
    "digital banking": 6,
    "blockchain": 6,
    "stablecoin": 6,
    "tokenization": 6,
    "central bank digital currency": 7,
    "cbdc": 6,
    "open banking": 6,
    "neobank": 5,
    "digital payments": 5,
    "cryptocurrency": 4,
    # Telecommunications / infrastructure
    "5g": 6,
    "6g": 7,
    "fiber broadband": 6,
    "submarine cable": 7,
    "satellite broadband": 7,
    "open ran": 7,
    "data center": 6,
    "telecommunications": 5,
    "broadband": 4,
    # Energy / batteries / fusion
    "nuclear fusion": 7,
    "battery plant": 6,
    "grid-scale storage": 7,
    "energy storage": 6,
    "perovskite solar": 7,
    "solar cell": 6,
    "hydrogen fuel": 6,
    "small modular reactor": 7,
    "fusion ignition": 8,
    # EVs / autonomous transport
    "ev battery": 6,
    "flying taxi": 6,
    "electric aircraft": 7,
    "charging network": 6,
    "autonomous vehicle": 6,
    "electric vehicle": 4,
    # Biotechnology / medical technology
    "gene editing": 8,
    "gene therapy": 6,
    "mrna vaccine": 7,
    "clinical trial": 5,
    "medical device": 6,
    "surgical robot": 7,
    "genome sequencing": 6,
    "protein folding": 7,
    "drug discovery": 6,
    # Robotics / industrial automation
    "industrial robot": 7,
    "warehouse automation": 7,
    "factory automation": 7,
    "humanoid": 7,
    "exoskeleton": 6,
    # Space / aerospace
    "rocket launch": 7,
    "reusable rocket": 8,
    "lunar mission": 7,
    "mars mission": 7,
    "space station": 6,
    "satellite constellation": 6,
    # Agriculture / manufacturing / education technology
    "precision agriculture": 7,
    "agritech": 7,
    "vertical farming": 6,
    "smart factory": 7,
    "industrial automation": 7,
    "additive manufacturing": 7,
    "3d printing": 6,
    "edtech": 5,
    "ai tutoring": 7,
    "adaptive learning": 6,
    # Scientific research infrastructure
    "particle accelerator": 7,
    "supercomputer": 7,
    "new exoplanet": 6,
    "materials science": 6,
    "weather forecasting model": 6,
    # Software / open source
    "open source software": 7,
    "linux kernel": 7,
    "programming language": 6,
    "developer tool": 5,
    "compiler": 6,
    # Geopolitics / technology policy
    "semiconductor sanctions": 7,
    "technology sanctions": 7,
    "digital sovereignty": 6,
    # Generic technology companies (1-3)
    "tesla": 3,
    "microsoft": 3,
    "apple": 2,
    "meta": 2,
    "amazon": 2,
    "samsung": 2,
    "alphabet": 2,
    "google": 2,
    # Consumer technology (2-4)
    "smart glasses": 4,
    "foldable phone": 3,
    "android": 2,
    "iphone": 2,
    "smartphone": 2,
    "wearable": 2,
    # Gaming
    "game engine": 3,
    "unreal engine": 3,
    "gaming": 2,
    "playstation": 2,
    "xbox": 2,
    "nintendo": 2,
    "steam": 2,
    "linux": 1,
}


def _keyword_regex(keyword: str) -> re.Pattern[str]:
    # CJK phrases have no word boundaries to anchor to; match them directly.
    if any(
        "\u4e00" <= ch <= "\u9fff"
        or "\u3040" <= ch <= "\u30ff"
        or "\uac00" <= ch <= "\ud7a3"
        for ch in keyword
    ):
        return re.compile(re.escape(keyword), re.IGNORECASE)
    # Optional trailing version suffix so model identifiers match
    # (e.g. "gpt5", "qwen3", "llama4") without matching longer words.
    return re.compile(rf"\b{re.escape(keyword)}(?:\d+(?:\.\d+)*)?\b", re.IGNORECASE)


KEYWORD_PATTERNS = {
    keyword: (_keyword_regex(keyword), weight) for keyword, weight in KEYWORDS.items()
}

# Ambiguous names that are common words outside AI: they only score when a
# technology context term also appears in the same story text.
AMBIGUOUS_KEYWORDS = {
    "glm": (7, ("ai", "llm", "language model", "large language", "chatbot", "zhipu")),
    "falcon": (
        7,
        (
            "ai",
            "llm",
            "language model",
            "large language",
            "tii",
            "technology innovation institute",
        ),
    ),
    "kimi": (
        8,
        ("ai", "llm", "language model", "large language", "moonshot", "chatbot"),
    ),
    "seed": (6, ("bytedance", "multimodal", "ai model", "language model", "seed team")),
    "apertus": (7, ("ai", "llm", "language model", "large language", "swiss")),
    "flux": (7, ("ai", "image model", "text-to-image", "diffusion", "black forest")),
    "sea-lion": (7, ("ai", "llm", "language model", "singapore")),
    # Generic finance/policy terms only score with technology context.
    "ipo": (
        5,
        ("tech", "technology", "chip", "semiconductor", "ai", "software", "startup"),
    ),
    "supply chain": (
        5,
        ("chip", "semiconductor", "technology", "ai", "battery", "solar"),
    ),
}
AMBIGUOUS_KEYWORD_PATTERNS = {
    keyword: (_keyword_regex(keyword), weight, contexts)
    for keyword, (weight, contexts) in AMBIGUOUS_KEYWORDS.items()
}

# Company/product alias groups: only the highest-weight match in a group
# scores per field, so "Alibaba's Qwen" or "Alphabet/Google DeepMind" do not
# stack points for the same entity.
KEYWORD_ALIAS_GROUPS = (
    {"google", "alphabet", "deepmind", "google deepmind"},
    {"openai", "chatgpt"},
    {"qwen", "alibaba"},
    {"mistral", "mistral ai"},
    {"tencent", "tencent hunyuan", "hunyuan"},
    {"bytedance", "doubao"},
    {"moonshot", "moonshot ai"},
)

# Low-quality / promotional signals: subtracted once per matched keyword.
NEGATIVE_KEYWORDS = {
    "best deals": -10,
    "discount code": -15,
    "coupon": -15,
    "affiliate": -10,
    "sponsored": -20,
    "advertorial": -20,
    "paid partnership": -20,
    "buy now": -10,
    "shopping guide": -8,
    "gift guide": -10,
    "black friday deals": -10,
    "prime day deals": -10,
    "giveaway": -10,
    "rumor": -4,
    "rumour": -4,
    "could launch": -4,
    "might launch": -4,
    "concept render": -5,
    "opinion": -3,
    "editorial": -3,
    "how to": -5,
    "tips and tricks": -7,
    "beginner's guide": -7,
    "you won't believe": -15,
    "what happens next": -10,
}
NEGATIVE_KEYWORD_PATTERNS = {
    keyword: (
        re.compile(rf"\b{re.escape(keyword)}\b", re.IGNORECASE),
        weight,
    )
    for keyword, weight in NEGATIVE_KEYWORDS.items()
}

TITLE_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "has",
    "in",
    "into",
    "is",
    "it",
    "its",
    "new",
    "of",
    "on",
    "or",
    "that",
    "the",
    "to",
    "with",
}

# Breaking-news lane: strong headline signals qualify alone; moderate signals
# additionally require corroboration by >= DEFAULT_BREAKING_MIN_INDEPENDENT_SOURCES
# independent sources. Breaking bypasses only the regular posting cooldown —
# never the AI gate, minimum score, or per-run post cap.
STRONG_BREAKING_KEYWORDS = (
    "emergency patch",
    "security emergency",
    "major cyberattack",
    "unprecedented cyberattack",
    "files for bankruptcy",
    "shuts down permanently",
    "service discontinued",
    "nationwide ban",
    "global recall",
    "nationwide outage",
    "fab fire",
)
MODERATE_BREAKING_KEYWORDS = (
    "officially launches",
    "officially unveils",
    "officially announces",
    "launches",
    "releases",
    "unveils",
    "introduces",
    "announces",
    "acquires",
    "acquisition",
    "merger",
    "lays off",
    "layoffs",
    "resigns",
    "steps down",
    "suspends",
    "banned",
    "bans",
    "sued",
    "lawsuit",
    "outage",
    "data breach",
    "hacked",
    "recall",
    "security alert",
    "breakthrough",
    "world's first",
    "open sources",
    "releases model weights",
    # Cross-category significant-event signals (still need corroboration or
    # first-party confirmation, plus the score/freshness bars).
    "achieves fusion ignition",
    "enters clinical trials",
    "receives fda approval",
    "awards contract",
    "wins contract",
    "files for ipo",
    "reports earnings",
    "successful launch",
    "orbital test",
    "first flight",
)
BREAKING_TITLE_KEYWORDS = STRONG_BREAKING_KEYWORDS + MODERATE_BREAKING_KEYWORDS
STRONG_BREAKING_PATTERN = re.compile(
    r"\b(?:" + "|".join(map(re.escape, STRONG_BREAKING_KEYWORDS)) + r")\b",
    re.IGNORECASE,
)
MODERATE_BREAKING_PATTERN = re.compile(
    r"\b(?:" + "|".join(map(re.escape, MODERATE_BREAKING_KEYWORDS)) + r")\b",
    re.IGNORECASE,
)
BREAKING_TITLE_PATTERN = re.compile(
    r"\b(?:" + "|".join(map(re.escape, BREAKING_TITLE_KEYWORDS)) + r")\b",
    re.IGNORECASE,
)

# Scoring tunables (deterministic pre-filter; AI gate runs only on shortlists).
DEFAULT_MIN_SCORE = 22
TITLE_SCORE_MULTIPLIER = 2
DESCRIPTION_SCORE_MULTIPLIER = 1
# (max age in hours, bonus) — first matching band wins; older than 24h is -10.
FRESHNESS_BONUSES = ((0.5, 10), (1.0, 8), (3.0, 5), (6.0, 2))
STALE_ARTICLE_PENALTY_HOURS = 24.0
STALE_ARTICLE_PENALTY = -10
STRONG_BREAKING_BONUS = 10
MODERATE_BREAKING_BONUS = 4
CORROBORATION_BONUS = 8  # exactly 2 independent sources
MAX_CORROBORATION_BONUS = 12  # 3+ independent sources
DEFAULT_BREAKING_MIN_SCORE = 28
DEFAULT_BREAKING_MAX_AGE_HOURS = 3.0
DEFAULT_BREAKING_COOLDOWN_MINUTES = 30.0
DEFAULT_BREAKING_MIN_INDEPENDENT_SOURCES = 2
MAX_ARTICLE_AGE_HOURS = 24
RETROSPECTIVE_PATTERN = re.compile(
    r"\b(?:best of (?:20\d{2}|the year)|year[- ]in[- ]review|looking back (?:at|on)|"
    r"(?:daily|weekly|monthly|yearly) round[- ]?up|most popular (?:stories|posts)|"
    r"in case you missed it|icymi)\b",
    re.IGNORECASE,
)

# Soft editorial diversity for the regular lane: if one category dominates the
# recent publishing window, its candidates take a score penalty in evaluation
# ORDER (breaking-eligible stories are exempt and never suppressed).
CATEGORY_DIVERSITY_WINDOW_POSTS = 12
CATEGORY_DIVERSITY_MAX_SHARE = 0.3
CATEGORY_DIVERSITY_PENALTY = 12

# First-party confirmation: an official vendor/lab feed announcing an actual
# release can confirm breaking news before independent media reports it.
# Rumors, teasers, previews, leaks and scheduled announcements never qualify.
FIRST_PARTY_SOURCE_MARKERS = (
    "openai",
    "anthropic",
    "deepmind",
    "google ai",
    "meta ai",
    "mistral",
    "cohere",
    "nvidia",
    "microsoft",
    "aws",
    "amazon ai",
    "baidu",
    "bytedance",
    "deepseek",
    "qwen",
    "moonshot",
    "sakana ai",
    "black forest",
    "aleph alpha",
    "kyutai",
)
RELEASE_VERB_PATTERN = re.compile(
    r"\b(?:officially launches|officially unveils|launches|releases|released|unveils|introduces|open-sources|opensources)\b",
    re.IGNORECASE,
)
NON_RELEASE_PATTERN = re.compile(
    r"\b(?:rumor|rumour|rumored|rumoured|teaser|teases|preview|leak|leaks|leaked|expected|scheduled|coming soon|will launch|will release|plans to|plan to|reportedly|could|might)\b",
    re.IGNORECASE,
)

# Free model-discovery endpoints (public, no key at this volume).
HUGGINGFACE_API_URL = "https://huggingface.co/api/models"
OPENROUTER_MODELS_API_URL = "https://openrouter.ai/api/v1/models"
HF_MIN_DOWNLOADS = 100
HF_MIN_LIKES = 15
HF_SIGNAL_MIN_DOWNLOADS = 25
HF_SIGNAL_MIN_LIKES = 3
MODEL_SIGNAL_TERMS = (
    "moe",
    "mixture of experts",
    "multimodal",
    "reasoning",
    "coder",
    "coding",
    "vision",
    "diffusion",
    "text-to-image",
    "text-to-video",
    "text-to-speech",
    "image generation",
    "video generation",
    "audio generation",
    "architecture",
    "flagship",
    "frontier",
)


def load_dotenv(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}
