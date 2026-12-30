"""Bilingual reader-facing updates, derived offline from the checked-in changelog.

No network, Git history or model API is required by a production build. Both
languages use the same major and explicitly standalone minor entries.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TPE = timezone(timedelta(hours=8))
SHA = re.compile(r"[0-9a-f]{40}\Z")
UI = {
    "zh": {"title": "SKYTICAL近期更新", "subtitle": "一起看看新變化", "close": "關閉更新通知", "replay": "重播翼標動畫", "stationTitle": "站長留言", "prevPhoto": "上一張照片", "nextPhoto": "下一張照片", "photoCaption": "neo生活碎片", "emailLabel": "不吝賜教", "history": "完整更新紀錄", "continue": "繼續閱讀"},
    "en": {"title": "SKYTICAL updates", "subtitle": "Let’s see what’s new", "close": "Close site updates", "replay": "Replay wing animation", "stationTitle": "A note from neo", "prevPhoto": "Previous photo", "nextPhoto": "Next photo", "photoCaption": "neo’s life lately", "emailLabel": "email me", "history": "Full changelog", "continue": "Keep reading"},
}


def compact(text, lang):
    if lang == "zh":
        text = re.sub(r"(?<=[\u2e80-\u9fff\uf900-\ufaff\uff01-\uff60]) +| +(?=[\u2e80-\u9fff\uf900-\ufaff\uff01-\uff60])", "", text)
    return re.sub(r" {2,}", " ", text).strip()


def station_photos(station):
    photos = station.get("photos", [])
    if not isinstance(photos, list):
        raise ValueError("station-note.photos must be an array")
    for i, photo in enumerate(photos):
        name = photo.get("file") if isinstance(photo, dict) else None
        if not (isinstance(name, str) and re.fullmatch(r"[\w-]+\.(?:jpe?g|png|webp|avif)", name, re.I)
                and (ROOT / "static" / name).is_file()):
            raise ValueError(f"station-note.photos[{i}]: invalid or missing static image")
        alt = photo.get("alt")
        if not isinstance(alt, dict) or not all(isinstance(alt.get(k), str) and alt[k].strip() for k in UI):
            raise ValueError(f"station-note.photos[{i}]: provide alt.zh and alt.en")
    return photos


def build_notices(raw, station, *, today=None):
    today = today or datetime.now(TPE).date()
    cutoff, end = (today - timedelta(days=14)).isoformat(), today.isoformat()
    rows, seen = [], set()
    for row in raw.get("entries", []) if isinstance(raw, dict) else []:
        if not isinstance(row, dict):
            continue
        notice = row.get("notice")
        if not isinstance(notice, dict):
            continue
        importance = notice.get("importance")
        if importance != "major" and not (
            importance == "minor" and notice.get("standalone") is True
        ):
            continue
        sha, day = row.get("commit", ""), str(row.get("date") or "")
        if not cutoff <= day <= end:
            continue
        if sha is not None and (not isinstance(sha, str) or not SHA.fullmatch(sha) or sha in seen):
            continue
        if not all(isinstance(row.get(lang), str) and row[lang].strip() for lang in UI):
            continue
        try:
            datetime.strptime(day, "%Y-%m-%d")
        except ValueError:
            continue
        if sha is not None:
            seen.add(sha)
        rows.append(row)
    rows.sort(key=lambda row: row["date"], reverse=True)
    # Expiry of older entries, styling and station-note edits are not new updates.
    latest = [(r["date"], r["zh"], r["en"]) for r in rows if r["date"] == rows[0]["date"]]
    version = hashlib.sha256(json.dumps(latest).encode()).hexdigest()[:16] if latest else ""
    photos = station_photos(station) if isinstance(station, dict) and station.get("enabled") is True else []
    result = {}
    for lang, labels in UI.items():
        note = None
        if isinstance(station, dict) and station.get("enabled") is True:
            message = (station.get("messages") or {}).get(lang)
            if isinstance(message, str) and message.strip():
                email = str(station.get("contactEmail") or "")
                note = {"message": compact(message, lang), "email": email if re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", email) else ""}
                note["photos"] = [{"file": p["file"], "alt": p["alt"][lang]} for p in photos]
        items = []
        for row in rows:
            notice = row["notice"]
            copy = row[lang]
            titles = notice.get("title")
            title = titles.get(lang) if isinstance(titles, dict) else None
            if isinstance(title, str) and title.strip():
                copy = copy.removeprefix(title + "\n")
            else:
                first_line = copy.split("\n", 1)[0]
                title = re.split(r"[，；。]", first_line)[0] if lang == "zh" else first_line.split(". ")[0].rstrip(".")
            item = {"date": row["date"], "title": compact(title, lang),
                    "copy": compact(copy, lang)}
            if notice.get("highlight") is True:
                item["highlight"] = True
            if isinstance(notice.get("link"), dict):
                item["link"] = notice["link"]
            items.append(item)
        result[lang] = {"version": version, "ui": labels, "station": note, "items": items}
    return result


@lru_cache(maxsize=1)
def notice_data():
    def read(name):
        try:
            return json.loads((ROOT / "config" / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
    return build_notices(read("changelog.json"), read("station-note.json"))
