"""YouTube and Pexels lookups for an exercise's media. Both degrade to ``None`` without an API key."""
import logging
from typing import List, Optional, Tuple

import httpx

from ..config import settings
from ..log_safety import describe_error

logger = logging.getLogger(__name__)


async def fetch_youtube_videos(name: str, muscle: Optional[str] = None) -> Tuple[Optional[str], Optional[str]]:
    key = settings.YOUTUBE_API_KEY
    if not key:
        return None, None
    base = "https://www.youtube.com/watch?v="
    queries = [
        f"{name} {muscle} ejercicio tutorial" if muscle else f"{name} ejercicio tutorial",
        f"{name} exercise gym" if muscle else f"{name} gym workout",
        f"{muscle} ejercicio" if muscle else f"{name} workout",
    ]
    ids: List[str] = []
    for query in queries:
        if len(ids) >= 2:
            break
        try:
            async with httpx.AsyncClient(timeout=8) as client:
                r = await client.get(
                    "https://www.googleapis.com/youtube/v3/search",
                    params={"part": "snippet", "q": query, "maxResults": 5, "type": "video", "key": key},
                )
            for item in r.json().get("items", []):
                vid = item.get("id", {}).get("videoId")
                if vid and vid not in ids:
                    ids.append(vid)
                if len(ids) >= 2:
                    break
        except Exception as e:  # deliberate: best effort: an external failure is logged and must not fail the request
            logger.warning("YouTube fetch failed: %s", describe_error(e))
    return (base + ids[0] if ids else None, base + ids[1] if len(ids) > 1 else None)


async def fetch_pexels_image(name: str, muscle: Optional[str] = None) -> Optional[str]:
    key = settings.PEXELS_API_KEY
    if not key:
        return None
    queries = [
        f"gym fitness ejercicio {name} {muscle}" if muscle else f"gym fitness ejercicio {name}",
        f"gym fitness {muscle} exercise" if muscle else "gym fitness exercise",
    ]
    for query in queries:
        if not query:
            continue
        try:
            async with httpx.AsyncClient(timeout=8) as client:
                r = await client.get(
                    "https://api.pexels.com/v1/search",
                    params={"query": query, "per_page": 1, "orientation": "landscape"},
                    headers={"Authorization": key},
                )
            data = r.json()
            if r.status_code != 200:
                logger.warning("Pexels API error %d", r.status_code)
                continue
            photos = data.get("photos", [])
            logger.info("Pexels search returned %d results", len(photos))
            if photos:
                return photos[0]["src"]["medium"]
        except Exception as e:  # deliberate: best effort: an external failure is logged and must not fail the request
            logger.warning("Pexels fetch failed: %s", describe_error(e))
    return None
