"""OpenStreetMap Overpass queries (e.g. toilets and shelters missing from Lipas).

OSM data © OpenStreetMap contributors, ODbL 1.0.
"""
from __future__ import annotations

import logging
import time

from .http import CachedClient, RejectedResponse

log = logging.getLogger(__name__)


BBox = tuple[float, float, float, float]   # south, west, north, east


def build_query(tags: dict[str, str], bboxes: list[BBox] | None = None) -> str:
    """All of Finland, or only the given bounding boxes (e.g. around protected areas)."""
    filt = "".join(f'["{k}"="{v}"]' for k, v in tags.items())
    if bboxes:
        parts = "".join(f"{t}{filt}({s:.4f},{w:.4f},{n:.4f},{e:.4f});"
                        for s, w, n, e in bboxes for t in ("node", "way"))
        return f"[out:json][timeout:300];({parts});out center tags;"
    return (
        "[out:json][timeout:300];"
        'area["ISO3166-1"="FI"][admin_level=2]->.fi;'
        f"(node{filt}(area.fi);way{filt}(area.fi););"
        "out center tags;"
    )


# A new result with fewer than this share of the previous result's elements is
# treated as incomplete. OSM data does not shrink by half in a week.
MIN_RATIO = 0.5
MIN_PREVIOUS = 20   # below this the previous result is too small to compare with


def check_complete(data: dict, min_elements: int = 0) -> None:
    """Raise ValueError if an Overpass response is incomplete.

    A busy Overpass server can answer HTTP 200 with only part of the elements and
    a "remark" such as "runtime error: Query timed out ..." or "... out of memory".
    """
    remark = str(data.get("remark") or "")
    if "error" in remark.lower():
        raise ValueError(f"incomplete Overpass result: {remark}")
    n = len(data.get("elements", []))
    if n < min_elements:
        raise ValueError(f"Overpass returned {n} elements, expected at least {min_elements} "
                         f"(previous result); treating it as incomplete")


def osm_base(data: dict | None) -> str:
    """Time of the OSM data an Overpass response is based on ("" if unknown).

    The value is an ISO 8601 UTC string such as "2026-12-15T19:50:00Z", so
    strings compare in time order.
    """
    if not data:
        return ""
    return str((data.get("osm3s") or {}).get("timestamp_osm_base") or "")


def check_not_older(data: dict, newest_base: str) -> None:
    """Raise RejectedResponse if the response's OSM data is older than what we already have.

    Fallback Overpass servers can lag behind the main one by weeks; their answer
    would silently drop features added to OSM since then.
    """
    base = osm_base(data)
    if newest_base and base and base < newest_base:
        raise RejectedResponse(f"OSM data from {base} is older than the cached result ({newest_base})")


def fetch(client: CachedClient, overpass_urls: str | list[str], tags: dict[str, str],
          bboxes: list[BBox] | None = None, deadline: float | None = None) -> list[dict]:
    """Query Overpass; tries each server in turn (public servers are often busy: 504/429).

    Incomplete results (error remark, or far fewer elements than the previous
    result) are rejected like failed requests. A result whose OSM data is older
    than the newest cached result (a lagging server) is rejected at once and the
    next server is tried. If every server fails, the cached result with the
    newest OSM data is used, so a busy Overpass does not make OSM features disappear
    from the output. After `deadline` (time.time() value) no server is queried
    and the cached result is used directly.
    """
    urls = [overpass_urls] if isinstance(overpass_urls, str) else list(overpass_urls)
    q = build_query(tags, bboxes)
    cached = {u: d for u in urls if (d := client.cached(u, method="POST", data={"data": q}, quiet=True))
              is not None}
    # The cached result with the newest OSM data (first server wins a tie or unknown times)
    newest_url = max(cached, key=lambda u: osm_base(cached[u]), default=None)
    prev = cached.get(newest_url) if newest_url else None
    newest_base = osm_base(prev)
    prev_n = len(prev.get("elements", [])) if prev else 0
    min_elements = int(prev_n * MIN_RATIO) if prev_n >= MIN_PREVIOUS else 0
    last: Exception | None = None
    data = None
    for i, url in enumerate(urls):
        if deadline is not None and time.time() >= deadline:
            log.warning("OSM time budget used up: not querying %s", url)
            break
        is_last = i == len(urls) - 1
        try:
            data = client.get_json(url, method="POST", data={"data": q}, retries=4, timeout_s=330,
                                   stale_ok=False, deadline=deadline,
                                   validate=lambda d: _validate(d, min_elements, newest_base))
            break
        except RuntimeError as e:
            last = e
            log.warning("Overpass server failed: %s%s", url, "" if is_last else ", trying the next one")
    if data is None:
        # Every server failed (or no time left): fall back to the cached result with the newest OSM data
        data = client.cached(newest_url, method="POST", data={"data": q}) if newest_url else None
        if data is None:
            raise RuntimeError(f"All Overpass servers failed and no cached result: {tags}") from last
    els = data.get("elements", [])
    base = osm_base(data)
    log.info("OSM %s: %d elements%s", tags, len(els), f" (OSM data of {base})" if base else "")
    return els


def _validate(data: dict, min_elements: int, newest_base: str) -> None:
    check_complete(data, min_elements)
    check_not_older(data, newest_base)
