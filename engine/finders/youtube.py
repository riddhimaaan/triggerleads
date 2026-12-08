"""YouTube triggers with yt-dlp (free): VE-1, VE-2, VE-3, VE-6, TH-1, TH-2 (prepares for Claude), TH-3.

One scan per channel (its latest 60 videos) feeds every selected trigger. Rules come from each
recipe's hit_when, so the recipe files are the single place the thresholds live.
"""
from __future__ import annotations

import json
import statistics
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone

from ..lead import Lead

DAY = 86400
YTDLP = [sys.executable, "-m", "yt_dlp", "--no-update", "--ignore-config", "--no-warnings"]
CHANNEL = "https://www.youtube.com/channel/{}"
WATCH = "https://www.youtube.com/watch?v={}"
THUMB = "https://i.ytimg.com/vi/{}/mqdefault.jpg"


# ---- fetching -------------------------------------------------------------------
def _ytdlp(args: list[str], timeout: int = 180) -> dict | None:
    try:
        r = subprocess.run(YTDLP + args, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None
    if r.returncode != 0 or not r.stdout.strip():
        return None
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        return None


def search_channels(ctx, query: str, n: int = 40, prefixes=("ytsearch", "ytsearchdate")) -> dict[str, str]:
    found: dict[str, str] = {}
    for prefix in prefixes:  # by relevance, then newest first
        ctx.meter.count_free("yt-dlp", "search")
        d = _ytdlp(["--flat-playlist", "-J", f"{prefix}{n}:{query}"])
        for e in (d or {}).get("entries") or []:
            cid = e.get("channel_id")
            if cid and cid not in found:
                found[cid] = e.get("channel") or e.get("uploader") or cid
    return found


def video_page(ctx, vid: str) -> dict:
    """One video's full page: exact upload time and the channel's subscriber count."""
    ctx.meter.count_free("yt-dlp", "video-page")
    d = _ytdlp(["--skip-download", "-J", WATCH.format(vid)], timeout=120) or {}
    ts = d.get("timestamp")
    if ts is None and d.get("upload_date"):
        ts = datetime.strptime(d["upload_date"], "%Y%m%d").replace(tzinfo=timezone.utc).timestamp()
    return {"subs": d.get("channel_follower_count"), "ts": ts}


def channel_videos(ctx, cid: str, now: float) -> dict | None:
    ctx.meter.count_free("yt-dlp", "channel-videos")
    d = _ytdlp(["--flat-playlist", "-J", "--extractor-args", "youtubetab:approximate_date",
                "--playlist-items", "1:60", CHANNEL.format(cid) + "/videos"])
    if not d:
        return None
    vids = []
    for e in d.get("entries") or []:
        ts = e.get("timestamp")
        vids.append({"id": e.get("id"), "title": e.get("title") or "", "views": e.get("view_count"), "ts": ts,
                     "age_days": round((now - ts) / DAY, 1) if ts else None})
    subs, src = d.get("channel_follower_count"), "channel page"
    if subs is None and vids and vids[0]["id"]:
        subs, src = video_page(ctx, vids[0]["id"]).get("subs"), "video page"
    return {"id": cid, "name": d.get("channel") or d.get("uploader") or cid, "subs": subs,
            "subs_source": src if subs is not None else None, "videos": vids}


# ---- checks (pure: no network) -----------------------------------------------------
def _band(subs: int, rule) -> bool:
    return rule is None or (rule[0] <= subs <= rule[1])


def _dated(ch) -> list[dict]:
    return [v for v in ch["videos"] if v["age_days"] is not None]


def _settled(ch) -> list[dict]:
    """Views-based checks skip videos under 7 days old and videos with no view count."""
    return [v for v in _dated(ch) if v["age_days"] >= 7 and v["views"] is not None]


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat() if ts else None


def check_new_channel(ch, rules) -> dict | None:  # VE-1
    v = _dated(ch)
    subs = ch["subs"] or 0
    if not v or len(ch["videos"]) >= 60 or len(v) < 3:  # must have seen the whole channel
        return None
    oldest = v[-1]
    if oldest["age_days"] > rules["first_upload_within_days"] or subs < rules["min_subscribers"]:
        return None
    per_week = len(v) / max(oldest["age_days"] / 7, 1)
    if per_week < rules["min_uploads_per_week"]:
        return None
    return {"summary": f"New channel: first video {oldest['age_days']:.0f} days ago, {len(v)} videos "
                       f"({per_week:.1f} a week), {subs:,} subscribers",
            "proof_url": WATCH.format(oldest["id"]), "when_ts": oldest["ts"], "confirm_video": oldest["id"],
            "facts": {"first_video_days_ago": round(oldest["age_days"]), "videos": len(v),
                      "per_week": round(per_week, 1), "subscribers": subs}}


def check_stopped(ch, rules) -> dict | None:  # VE-2
    v = _dated(ch)
    subs = ch["subs"] or 0
    if not v or not _band(subs, rules.get("subscribers_between")):
        return None
    lo, hi = rules["last_upload_days_between"]
    latest = v[0]["age_days"]
    if not lo <= latest <= hi:
        return None
    before = [x for x in v[1:] if latest < x["age_days"] <= latest + 90]
    if len(before) + 1 < rules["min_uploads_in_90_days_before_gap"]:
        return None
    return {"summary": f"No new video for {latest:.0f} days, after {len(before) + 1} uploads in the 90 days before",
            "proof_url": WATCH.format(v[0]["id"]), "when_ts": v[0]["ts"], "confirm_video": v[0]["id"],
            "facts": {"days_since_last_video": round(latest), "uploads_before_gap": len(before) + 1,
                      "subscribers": subs}}


def check_views_dropping(ch, rules) -> dict | None:  # VE-3
    v = _dated(ch)
    subs = ch["subs"] or 0
    if not v or v[0]["age_days"] > rules["uploaded_within_days"] or not _band(subs, rules.get("subscribers_between")):
        return None
    n1, n2 = rules["latest_n"], rules["previous_n"]
    views = [x["views"] for x in _settled(ch)]
    if len(views) < n1 + n2:
        return None
    a, b = statistics.median(views[:n1]), statistics.median(views[n1:n1 + n2])
    if b < rules["min_previous_median_views"] or a > (1 - rules["median_drop_pct_at_least"] / 100) * b:
        return None
    drop = round((1 - a / b) * 100)
    return {"summary": f"Views down {drop}%: last {n1} videos median {a:,.0f} vs {b:,.0f} for the {n2} before",
            "proof_url": CHANNEL.format(ch["id"]) + "/videos", "when_ts": v[0]["ts"],
            "facts": {"recent_median_views": round(a), "previous_median_views": round(b), "drop_pct": drop,
                      "subscribers": subs}}


MILESTONES = (10_000, 100_000)


def check_milestone(ch, rules, last_seen: tuple[str, int] | None) -> dict | None:  # VE-6
    subs = ch["subs"]
    if not subs:
        return None
    if last_seen:  # later runs: crossed since we last looked
        prev = last_seen[1]
        crossed = [m for m in MILESTONES if prev < m <= subs]
        if not crossed:
            return None
        m = crossed[-1]
        note = f"crossed {m:,} since {last_seen[0]} ({prev:,} then, {subs:,} now)"
    else:  # first run: just above a milestone
        bands = [b for b in rules["first_run_bands"] if b[0] <= subs <= b[1]]
        if not bands:
            return None
        m = bands[0][0]
        note = f"{subs:,} subscribers, just past {m:,}"
    return {"summary": f"Subscriber milestone: {note}", "proof_url": CHANNEL.format(ch["id"]), "when_ts": None,
            "facts": {"milestone": m, "subscribers": subs}}


def check_low_views(ch, rules) -> dict | None:  # TH-1
    v = _dated(ch)
    subs = ch["subs"] or 0
    if not v or v[0]["age_days"] > rules["uploaded_within_days"] or not _band(subs, rules.get("subscribers_between")):
        return None
    views = [x["views"] for x in _settled(ch)][: rules["last_n_long_videos"]]
    if len(views) < 5:
        return None
    med = statistics.median(views)
    pct = med / subs * 100
    if pct >= rules["median_views_below_pct_of_subs"]:
        return None
    return {"summary": f"Videos reach about {pct:.1f}% of subscribers (median {med:,.0f} views, {subs:,} subscribers)",
            "proof_url": CHANNEL.format(ch["id"]) + "/videos", "when_ts": None,
            "facts": {"median_views": round(med), "subscribers": subs, "views_pct_of_subs": round(pct, 1)}}


def check_one_hit(ch, rules, now: float) -> dict | None:  # TH-3
    subs = ch["subs"] or 0
    if not _band(subs, rules.get("subscribers_between")):
        return None
    last = _settled(ch)[: rules["last_n_videos"]]
    if len(last) < 8:
        return None
    med = statistics.median([x["views"] for x in last])
    fresh = rules.get("fresh_within_days", 90)
    for i, x in enumerate(last):
        after = last[:i]
        if (med > 0 and x["views"] >= rules["spike_x_median_at_least"] * med and x["age_days"] <= fresh
                and len(after) >= 2 and all(y["views"] < rules["after_spike_below_x_median"] * med for y in after)):
            return {"summary": f"'{x['title'][:70]}' got {x['views']:,} views ({x['views'] / med:.0f}x the usual "
                               f"{med:,.0f}); the {len(after)} videos since are back to normal",
                    "proof_url": WATCH.format(x["id"]), "when_ts": x["ts"],
                    "facts": {"hit_video": x["title"], "hit_views": x["views"], "median_views": round(med),
                              "videos_since": len(after)}}
    return None


def check_thumbnails(ch, rules) -> dict | None:  # TH-2: only prepares; Claude decides
    v = _dated(ch)
    subs = ch["subs"] or 0
    if not v or v[0]["age_days"] > 30 or not _band(subs, rules.get("subscribers_between", [1000, 500000])):
        return None
    ids = [x["id"] for x in v[: rules.get("last_n_videos", 10)] if x["id"]]
    if len(ids) < 5:
        return None
    return {"summary": "Thumbnails to review", "proof_url": CHANNEL.format(ch["id"]) + "/videos", "when_ts": None,
            "facts": {"thumbnails": [THUMB.format(i) for i in ids]}, "judge": True}


# ---- run --------------------------------------------------------------------------
def run(ctx, recipes: list[dict]) -> list[Lead]:
    by_id = {r["id"]: r for r in recipes}
    queries = ctx.inputs.get("queries") or []
    if not queries:
        ctx.note("YouTube triggers skipped: there are no niche keywords. Add them with /triggerleads:setup.")
        return []
    max_channels = int(ctx.inputs.get("max_channels", 150))
    now = time.time()

    channels: dict[str, str] = {}
    for q in queries:
        for cid, name in search_channels(ctx, q).items():
            channels.setdefault(cid, name)
    cids = list(channels)[:max_channels]
    ctx.log(f"YouTube: {len(channels)} channels found from {len(queries)} searches; checking {len(cids)}")

    def scan(cid):
        try:
            return channel_videos(ctx, cid, now)
        except Exception as e:  # one bad channel must not stop the run
            ctx.log(f"  channel {cid} failed: {e}")
            return None

    leads: list[Lead] = []
    done = 0
    with ThreadPoolExecutor(6) as pool:
        for ch in pool.map(scan, cids):
            done += 1
            if done % 20 == 0:
                ctx.log(f"  {done}/{len(cids)} channels checked")
            if not ch:
                continue
            ctx.stats_add("youtube channels checked")
            leads += _check_channel(ctx, ch, by_id, now)
    return leads


def _check_channel(ctx, ch, by_id: dict, now: float) -> list[Lead]:
    out = []
    hits: list[tuple[dict, dict]] = []
    rules = lambda rid: by_id[rid].get("hit_when", {}) | {"fresh_within_days": by_id[rid].get("fresh_within_days")}
    if "VE-1" in by_id and (h := check_new_channel(ch, rules("VE-1"))):
        hits.append((by_id["VE-1"], h))
    if "VE-2" in by_id and _near_stop_window(ch, rules("VE-2")):
        _confirm_latest(ctx, ch, now)  # dates get coarse after 4 weeks; read the exact one
        if h := check_stopped(ch, rules("VE-2")):
            hits.append((by_id["VE-2"], h))
    if "VE-3" in by_id and (h := check_views_dropping(ch, rules("VE-3"))):
        hits.append((by_id["VE-3"], h))
    if "VE-6" in by_id and ch["subs"]:
        if h := check_milestone(ch, rules("VE-6"), ctx.history.last(ch["id"])):
            hits.append((by_id["VE-6"], h))
    if ch["subs"]:
        ctx.history.add(ch["id"], ch["subs"])
    if "TH-1" in by_id and (h := check_low_views(ch, rules("TH-1"))):
        hits.append((by_id["TH-1"], h))
    if "TH-3" in by_id and (h := check_one_hit(ch, rules("TH-3"), now)):
        hits.append((by_id["TH-3"], h))
    if "TH-2" in by_id and (h := check_thumbnails(ch, rules("TH-2"))):
        hits.append((by_id["TH-2"], h))

    for recipe, h in hits:
        if recipe["id"] == "VE-1":  # confirm the exact start date from the oldest video's page
            exact = video_page(ctx, h["confirm_video"]).get("ts")
            if exact:
                age = (now - exact) / DAY
                if age > recipe["hit_when"]["first_upload_within_days"]:
                    continue
                h["when_ts"] = exact
                h["facts"]["first_video_days_ago"] = round(age)
        if recipe["id"] == "TH-2":  # one numbered image of the thumbnails for Claude to look at
            ctx.meter.count_free("yt-dlp", "thumbnails")
            try:
                from ..images import tile
                path = tile(h["facts"]["thumbnails"], ctx.files / "thumbs" / f"{ch['id']}.jpg")
            except Exception as e:
                ctx.log(f"  thumbnail image for {ch['name']} failed: {e}")
                path = None
            if not path:
                continue
            h["facts"]["thumbnail_image"] = str(path)
        out.append(Lead(
            recipe=recipe["key"], trigger_id=recipe["id"], entity=f"yt:{ch['id']}", name=ch["name"],
            summary=h["summary"], proof_url=h["proof_url"],
            when=_iso(h["when_ts"]) or date.today().isoformat(),
            facts={**h["facts"], "channel_url": CHANNEL.format(ch["id"]), "subscribers_source": ch["subs_source"]},
            needs_judge=bool(h.get("judge")),
            judge_note=("Open facts.thumbnail_image (newest = 1). Lead only if 3+ are plain video frames "
                        "or they share no style at all.") if h.get("judge") else None,
        ))
    return out


def _near_stop_window(ch, rules) -> bool:
    v = _dated(ch)
    if not v:
        return False
    lo, hi = rules["last_upload_days_between"]
    return lo - 7 <= v[0]["age_days"] <= hi + 15


def _confirm_latest(ctx, ch, now: float) -> None:
    v = _dated(ch)
    exact = video_page(ctx, v[0]["id"]).get("ts")
    if exact:
        v[0]["ts"] = exact
        v[0]["age_days"] = round((now - exact) / DAY, 1)
