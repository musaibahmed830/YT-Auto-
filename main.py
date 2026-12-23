"""
Runs the full YouTube automation pipeline end-to-end.
Supports:
1. Episodic Story Series Mode (Main 1-min video + 20-sec Shorts uploaded together)
2. Focused Growth Mode (Shorts first, optional weekly explainer)
100% Free Stack: Gemini / Groq + Edge-TTS + Pexels + YouTube API
"""

from __future__ import annotations

import os
import sys
import traceback
from datetime import datetime, timezone
import json
import subprocess
from typing import Optional, Dict, Any
from dotenv import load_dotenv

load_dotenv()

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "src"))

from seo_research import research_keywords
from generate_script import generate_script
from generate_voiceover import generate_voiceover
from fetch_visuals import fetch_clips, fetch_person_photos
from assemble_video import assemble_video, assemble_synced_video
from generate_thumbnail import generate_thumbnail
from upload_youtube import upload_video, _get_youtube_client
from growth_engine import (CATEGORY_IDS, choose_topic, load_state, record_upload, refresh_stats, rss_candidates, save_state)
from story_series import (
    get_next_pending_episode,
    mark_episode_completed,
    plan_series,
    load_series_state,
    ensure_scenes,
)

WORK_DIR = "work"
OUTPUT_DIR = "output"


def _process_video_package(package: dict, is_short: bool = False, episode_num: Optional[int] = None, *, growth: bool = False, niche: str = "entertainment") -> str:
    """
    Renders and uploads a single video (either full 60s main video or 20s Shorts).
    Returns the uploaded YouTube video ID.
    """
    suffix = f"_short_ep{episode_num}" if (is_short and episode_num) else (f"_main_ep{episode_num}" if episode_num else ("_short" if is_short else "_main"))
    title = package["title"]
    if is_short and "#shorts" not in title.lower():
        title = f"{title} #shorts" if growth else f"{title[:50]} #shorts"

    print(f"\n--- Processing {'YouTube SHORT' if is_short else 'MAIN VIDEO'}: '{title}' ---")

    # 1. Prepare synchronized scene structure
    scenes = ensure_scenes(package)
    orientation = "vertical" if is_short else "horizontal"
    max_duration = (50.0 if is_short else 240.0) if growth else (22.0 if is_short else 90.0)
    video_out = os.path.join(OUTPUT_DIR, f"video{suffix}.mp4")
    sc_work_dir = os.path.join(WORK_DIR, f"sync{suffix}")

    print(f"[pipeline] Rendering 1:1 synchronized {orientation} video ({len(scenes)} scenes)...")
    assemble_synced_video(
        scenes=scenes,
        title_text=package["title"],
        out_path=video_out,
        work_dir=sc_work_dir,
        orientation=orientation,
        max_duration=max_duration,
        strict=growth,
    )
    if growth:
        validate_render(video_out, is_short)

    # 2. Attractive Thumbnail (generated for all videos, including Shorts)
    thumb_path = os.path.join(OUTPUT_DIR, f"thumb{suffix}.jpg")
    badge = f"EPISODE {episode_num:02d}" if episode_num else ("SHORTS" if is_short else None)
    print(f"[pipeline] Generating attractive thumbnail: {thumb_path}...")
    generate_thumbnail(
        video_path=video_out,
        title_text=package["title"],
        out_path=thumb_path,
        badge_text=badge,
        vertical=is_short,
    )

    # 5. YouTube Upload
    privacy = os.environ.get("YT_PRIVACY_STATUS", "public")
    tags = list(package.get("tags", []))
    if is_short and "shorts" not in [t.lower() for t in tags]:
        tags.append("shorts")

    if os.environ.get("YT_DRY_RUN", "0") == "1":
        print(f"[pipeline] Dry run: rendered {video_out}; no upload.")
        return ""
    print(f"[pipeline] Uploading to YouTube as {privacy}...")
    video_id = upload_video(
        video_path=video_out,
        title=title,
        description=package["description"],
        tags=tags,
        thumbnail_path=thumb_path,
        privacy_status=privacy,
        category_id=CATEGORY_IDS[niche] if growth else "22",
    )
    print(f"[pipeline] Uploaded successfully: https://www.youtube.com/watch?v={video_id}")
    return video_id



def validate_render(path: str, is_short: bool) -> None:
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_streams",
                            "-show_format", "-of", "json", path],
                           capture_output=True, text=True, check=True)
    data = json.loads(probe.stdout)
    video = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    audio = next((s for s in data["streams"] if s["codec_type"] == "audio"), None)
    duration = float(data["format"]["duration"])
    size = (1080, 1920) if is_short else (1920, 1080)
    bounds = (15, 51) if is_short else (90, 241)
    if not video or not audio or (video["width"], video["height"]) != size:
        raise RuntimeError("Media QA failed: incorrect aspect ratio or missing audio/video")
    if not bounds[0] <= duration <= bounds[1]:
        raise RuntimeError(f"Media QA failed: duration {duration:.1f}s outside {bounds}")
    if abs(float(audio.get("duration", duration)) - float(video.get("duration", duration))) > 1:
        raise RuntimeError("Media QA failed: audio and video are misaligned")


def run_growth():
    state = load_state()
    now = datetime.now(timezone.utc)
    slot = os.environ.get("GITHUB_RUN_ID") or now.isoformat()
    dry_run = os.environ.get("YT_DRY_RUN", "0") == "1"
    if not dry_run and state["uploads"]:
        try:
            refresh_stats(state, _get_youtube_client())
        except Exception as exc:
            print(f"[growth] Performance refresh unavailable: {type(exc).__name__}")
        save_state(state)
    candidates = rss_candidates(os.environ.get("GROWTH_GEO", "US").upper())
    formats = ["long"] if os.environ.get("GROWTH_LONG_FORM", "0") == "1" else ["short"]
    for format in formats:
        if any(x.get("slot") == slot and x.get("format") == format for x in state["uploads"]):
            print(f"[growth] Already uploaded {format} for this run; skipping.")
            continue
        topic = choose_topic(state, candidates)
        if topic is None:
            print("[growth] No fresh eligible topic; skipping rather than repeating content.")
            continue
        print(f"[growth] {format}: {topic['niche']} / {topic['topic']}")
        keywords = research_keywords(topic["topic"])
        package = generate_script(topic["topic"], seo_keywords=keywords, format=format, research=topic)
        if topic.get("articles"):
            package["description"] += "\n\nResearch leads:\n" + "\n".join(
                article["url"] for article in topic["articles"])
        package["description"] += "\n\nOriginal AI-assisted narration. Illustrative stock visuals; not footage of the actual event."
        if format == "short":
            package["description"] += "\n\n#Shorts"
        video_id = _process_video_package(package, is_short=format == "short", growth=True, niche=topic["niche"])
        if video_id:
            record_upload(state, topic, video_id, package["title"], format, slot)
        elif not dry_run:
            raise RuntimeError("Upload did not return a video ID")


def run():
    os.makedirs(WORK_DIR, exist_ok=True)
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    # 1. Check if a new story prompt was provided via environment variable
    story_prompt = os.environ.get("STORY_PROMPT", "").strip()
    if story_prompt and os.environ.get("YT_DRY_RUN", "0") != "1":
        ep_count = int(os.environ.get("STORY_EPISODES") or "5")
        print(f"[main] New story prompt detected: '{story_prompt[:60]}...'")
        plan_series(story_prompt, total_episodes=ep_count)

    # 2. Check if there is an active episodic series with pending episodes
    pending_ep = get_next_pending_episode()
    if pending_ep and os.environ.get("YT_DRY_RUN", "0") != "1":
        ep_num = pending_ep["episode_number"]
        print(f"\n========================================================")
        print(f"🎬 EXECUTING EPISODIC STORY: Episode {ep_num} - '{pending_ep.get('episode_title')}'")
        print(f"========================================================")

        # Upload Main Video (60s, 16:9)
        main_vid_id = _process_video_package(pending_ep["full_script"], is_short=False, episode_num=ep_num)

        # Upload YouTube Short (20s, 9:16)
        short_vid_id = _process_video_package(pending_ep["short_script"], is_short=True, episode_num=ep_num)

        # Mark completed in state
        mark_episode_completed(ep_num, main_video_id=main_vid_id, short_video_id=short_vid_id)
        print(f"\n🎉 Episode {ep_num} complete! Both Main Video and Short are live on YouTube.")
        return

    # 3. Focused growth mode; no automatic low-value duplicate regular video.
    run_growth()


if __name__ == "__main__":
    try:
        run()
    except Exception:
        print("Pipeline failed:")
        traceback.print_exc()
        sys.exit(1)

