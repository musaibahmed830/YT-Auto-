"""Focused topic selection, upload history and lightweight performance feedback.

Uses only standard library until a real YouTube client is requested.
RSS headlines are research leads, not independent verification.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from urllib.parse import urlparse
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

STATE = Path("growth_state.json")
WEIGHTS = {"entertainment": .60, "sports": .25, "technology": .15}
CATEGORY_IDS = {"entertainment": "24", "sports": "17", "technology": "28"}
KEYWORDS = {
    "entertainment": ("movie", "film", "cinema", "trailer", "marvel", "actor", "actress", "hollywood", "director", "netflix", "avengers", "box office"),
    "sports": ("football", "nba", "nfl", "cricket", "basketball", "soccer", "champions league", "tennis", "formula 1", "f1", "premier league"),
    "technology": ("artificial intelligence", "ai", "apple", "nvidia", "robot", "smartphone", "software", "google", "chip", "technology", "chatgpt"),
}
BLOCKED = re.compile(r"\b(death|dead|killed|shooting|shootings|murder|attack|bomb|war|scam|injury|injured|abuse|allegations?|leak|leaked|election|politics|security flaw)\b", re.I)
EVERGREEN = {
    "entertainment": [
        "How movie match cuts connect two completely different scenes",
        "Why practical effects can make a movie feel more believable",
        "How film sound design creates suspense before anything happens",
        "Why movie trailers use rising tension and sudden silence",
        "How filmmakers make miniature models look enormous",
        "Why color palettes change how we feel about a movie scene",
        "How visual foreshadowing rewards a second watch",
        "The difference between a plot twist and a surprise ending",
        "Why movie editors use reaction shots",
        "How animation uses anticipation to make movements believable",
        "How filmmakers create depth with foreground framing",
        "Why a compelling movie villain needs believable motivation",
        "How lighting changes the mood of the same film set",
        "Why silent moments can be more powerful than dialogue",
        "How a movie's opening scene establishes its world",
        "How filmmakers create tension with cross-cutting",
        "Why costumes help audiences understand movie characters",
        "How movie scores use recurring themes to tell a story",
        "How film perspective changes the scale of an object",
        "Why movie scenes use complementary colors",
        "How sound effects are created with everyday objects",
        "Why negative space creates suspense in cinema",
        "How storytellers make a satisfying ending",
        "How filmmakers create a sense of speed with editing",
    ],
    "sports": [
        "Why football teams use overlapping runs to create space",
        "How basketball pick-and-roll creates options",
        "Why cricket field placement changes with the batter",
        "How football teams use pressing triggers",
        "Why tennis players vary the direction of their serve",
        "How basketball spacing opens driving lanes",
        "Why football goalkeepers narrow shooting angles",
        "How Formula 1 tire strategies affect race pace",
        "Why football teams build from the back",
        "How basketball players use a screen away from the ball",
    ],
    "technology": [
        "Why AI chatbots sometimes invent an answer",
        "How computer chips use billions of tiny switches",
        "Why smartphone cameras combine multiple exposures",
        "How a QR code remains readable when partly damaged",
        "What a neural network actually learns from examples",
        "How noise-cancelling headphones reduce background sound",
    ],
}


def normalize(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", value.lower()))


def classify(title: str) -> str | None:
    if BLOCKED.search(title):
        return None
    normalized = f" {normalize(title)} "
    scores = {key: sum(f" {word} " in normalized for word in words) for key, words in KEYWORDS.items()}
    best = max(scores, key=scores.get)
    return best if scores[best] else None


def load_state(path: Path = STATE) -> dict:
    if not path.exists():
        return {"version": 1, "uploads": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data.get("uploads"), list):
        raise ValueError("Invalid growth state; refusing to discard upload history")
    return data


def save_state(state: dict, path: Path = STATE) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def rss_candidates(geo: str = "US") -> list[dict]:
    if not re.fullmatch(r"[A-Z]{2}", geo):
        raise ValueError("GROWTH_GEO must be a two-letter country code")
    try:
        req = Request(f"https://trends.google.com/trending/rss?geo={geo}",
                      headers={"User-Agent": "Mozilla/5.0"})
        with urlopen(req, timeout=15) as response:
            root = ET.fromstring(response.read(2_000_000))
    except Exception as exc:
        print(f"[growth] Trends unavailable: {type(exc).__name__}; using evergreen topics.")
        return []
    result = []
    for rank, item in enumerate(root.findall(".//item")):
        title = (item.findtext("title") or "").strip()
        niche = classify(title)
        if not niche:
            continue
        articles = []
        for news in item.findall("{*}news_item"):
            headline = (news.findtext("{*}news_item_title") or "").strip()
            url = (news.findtext("{*}news_item_url") or "").strip()
            if headline and urlparse(url).scheme == "https" and not BLOCKED.search(headline):
                articles.append({"headline": headline[:200], "url": url[:500]})
        # Require multiple publisher domains before using a current topic as a lead.
        if len({urlparse(a["url"]).netloc for a in articles}) < 2:
            continue
        result.append({"topic": title, "niche": niche, "articles": articles[:3],
                       "rank": rank, "kind": "trend"})
    return result


def _similar(left: str, right: str) -> bool:
    a, b = set(normalize(left).split()), set(normalize(right).split())
    return bool(a and b and len(a & b) / len(a | b) >= .75)


def choose_topic(state: dict, candidates: list[dict]) -> dict | None:
    uploads = state["uploads"]
    recent = [x for x in uploads[-60:] if x.get("format") == "short"]
    counts = Counter(x["niche"] for x in recent)
    desired = dict(WEIGHTS)
    # Mild feedback using age-normalized 48h+ Shorts public views, not raw newest counts.
    averages = {}
    for niche in WEIGHTS:
        samples = [x["views"] for x in recent if x["niche"] == niche and x.get("mature") and isinstance(x.get("views"), int)]
        if len(samples) >= 3:
            averages[niche] = sorted(samples)[len(samples) // 2]
    if len(averages) >= 2:
        baseline = max(1, sum(averages.values()) / len(averages))
        for niche, avg in averages.items():
            desired[niche] *= min(1.4, max(.7, (avg + 1) / baseline))
    total = sum(desired.values())
    ranked = sorted(desired, key=lambda k: desired[k] / total * (len(recent) + 1) - counts[k], reverse=True)
    used = [x["topic"] for x in uploads[-90:]]
    for niche in ranked:
        eligible = [c for c in candidates if c.get("niche") == niche and not any(_similar(c["topic"], t) for t in used)]
        if eligible:
            return min(eligible, key=lambda c: c["rank"])
        for topic in EVERGREEN[niche]:
            if not any(_similar(topic, t) for t in used):
                return {"topic": topic, "niche": niche, "articles": [], "kind": "evergreen"}
    return None


def refresh_stats(state: dict, youtube, now: datetime | None = None) -> None:
    now = now or datetime.now(timezone.utc)
    rows = [x for x in state["uploads"][-50:] if x.get("video_id")]
    if not rows:
        return
    try:
        data = youtube.videos().list(part="statistics", id=",".join(x["video_id"] for x in rows)).execute()
        stats = {x["id"]: x["statistics"] for x in data.get("items", [])}
        for row in rows:
            age = now - datetime.fromisoformat(row["published_at"])
            if age.total_seconds() >= 48 * 3600 and row["video_id"] in stats and not row.get("mature"):
                row["views"] = int(stats[row["video_id"]].get("viewCount", 0))
                row["mature"] = True
    except Exception as exc:
        print(f"[growth] Analytics unavailable ({type(exc).__name__}); using initial topic weights.")


def record_upload(state: dict, topic: dict, video_id: str, title: str, format: str, slot: str) -> None:
    state["uploads"].append({"topic": topic["topic"], "niche": topic["niche"],
                             "kind": topic["kind"], "video_id": video_id, "title": title,
                             "format": format, "slot": slot,
                             "published_at": datetime.now(timezone.utc).isoformat()})
    save_state(state)


def validate_package(package: dict, format: str) -> dict:
    if not isinstance(package, dict):
        raise ValueError("Script must be an object")
    title = package.get("title")
    description = package.get("description")
    scenes = package.get("scenes")
    tags = package.get("tags")
    bounds = (40, 88, 4, 8) if format == "short" else (245, 440, 12, 28)
    if not isinstance(title, str) or not 8 <= len(title.strip()) <= 85 or title.endswith((":", "...")):
        raise ValueError("Incomplete or invalid title")
    if not isinstance(description, str) or len(description.strip()) < 30:
        raise ValueError("Missing meaningful description")
    if not isinstance(scenes, list) or not bounds[2] <= len(scenes) <= bounds[3]:
        raise ValueError("Wrong number of scenes")
    for scene in scenes:
        if not isinstance(scene, dict) or not isinstance(scene.get("text"), str) or not scene["text"].strip().endswith((".", "!", "?")):
            raise ValueError("Scene lacks a complete sentence")
        if not isinstance(scene.get("visual_search"), str) or not scene["visual_search"].strip():
            raise ValueError("Scene missing visual search")
    if len({normalize(scene["visual_search"]) for scene in scenes}) < min(len(scenes), 3):
        raise ValueError("Too little visual variety")
    narration = " ".join(s["text"].strip() for s in scenes)
    if not bounds[0] <= len(narration.split()) <= bounds[1]:
        raise ValueError("Narration length is outside target range")
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        raise ValueError("Invalid tags")
    package["title"] = title.strip()
    package["narration"] = narration
    package["tags"] = list(dict.fromkeys(t.strip() for t in tags if t.strip() and len(t.strip()) <= 50))[:8]
    return package
