import html as html_module
import json
import re
from typing import Any

SIZE_UNITS = {
    "b": 1,
    "kb": 1024,
    "mb": 1024**2,
    "gb": 1024**3,
}


def strip_tags(fragment: str) -> str:
    text = re.sub(r"<[^>]+>", " ", fragment)
    return html_module.unescape(re.sub(r"\s+", " ", text)).strip()


def parse_size(text: str) -> int | None:
    match = re.match(r"^\s*([\d.,]+)\s*(gb|mb|kb|b)\s*$", text.strip(), re.IGNORECASE)
    if not match:
        return None
    number = float(match.group(1).replace(",", ""))
    return int(number * SIZE_UNITS[match.group(2).lower()])


def jsonld_videogame(page: str) -> dict[str, Any]:
    for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.DOTALL):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("@type") == "VideoGame":
            return data
    return {}


def org_names(value: Any) -> list[str]:
    names = []
    if isinstance(value, list):
        for entry in value:
            if isinstance(entry, dict) and entry.get("name"):
                names.append(html_module.unescape(str(entry["name"])).strip())
            elif isinstance(entry, str):
                names.append(html_module.unescape(entry).strip())
    elif isinstance(value, dict) and value.get("name"):
        names.append(html_module.unescape(str(value["name"])).strip())
    return [n for n in names if n]


def metadata_lines(fragment: str) -> list[tuple[str, str, list[str]]]:
    lines = []
    for match in re.finditer(
        r'<span class="game-metadatas__label[^"]*">([^<]*)</span>\s*'
        r'<span class="game-metadatas__value[^"]*">(.*?)</span>',
        fragment,
        re.DOTALL,
    ):
        label = strip_tags(match.group(1))
        raw_value = match.group(2)
        links = [strip_tags(text) for text in re.findall(r'<a[^>]*>(.*?)</a>', raw_value, re.DOTALL)]
        value = strip_tags(raw_value)
        lines.append((label, value, [link for link in links if link]))
    return lines


def parse_releases(value: str) -> list[dict[str, Any]]:
    releases = []
    for match in re.finditer(r"([^,()]+?)\s*\((\d{4})\)", value):
        country = match.group(1).strip()
        if country:
            releases.append({"country": country, "year": int(match.group(2))})
    return releases


def split_accordions(fragment: str) -> list[tuple[str, str]]:
    blocks = []
    for match in re.finditer(
        r'<details class="game-metadatas__accordion">(.*?)</details>', fragment, re.DOTALL
    ):
        body = match.group(1)
        summary = re.search(r'<summary[^>]*>.*?<span class="game-metadatas__label">(.*?)</span>', body, re.DOTALL)
        platform = strip_tags(summary.group(1)) if summary else ""
        blocks.append((platform, body))
    return blocks


def parse_downloads(page: str) -> list[dict[str, Any]]:
    versions = []
    for match in re.finditer(
        r'<div class="game-downloads__platforms" id="downloads_[^"]*"[^>]*>(.*?)(?=<div class="game-downloads__platforms" id=|$)',
        page,
        re.DOTALL,
    ):
        block = match.group(1)
        title = re.search(r'game-downloads__platforms-title">(.*?)<', block)
        platform = strip_tags(title.group(1)).removesuffix(" version").strip() if title else ""
        files = []
        for entry in re.finditer(r'data-file-size="(\d+)"(.*?)(?=data-file-size=|$)', block, re.DOTALL):
            size_bytes = int(entry.group(1))
            info = entry.group(2)
            texts = re.findall(r'game-downloads__platform-text">(.*?)</div>', info, re.DOTALL)
            language = ""
            size_text = ""
            for text in texts:
                cleaned = strip_tags(text)
                if parse_size(cleaned) is not None and not size_text:
                    size_text = cleaned
                elif cleaned and not language:
                    language = cleaned
            files.append({
                "size_bytes": size_bytes,
                "size_text": size_text or None,
                "language": language or None,
            })
        if platform:
            versions.append({"platform": platform, "files": files})
    return versions


def parse_game_page(page: str, requested_slug: str, final_url: str) -> dict[str, Any]:
    vg = jsonld_videogame(page)
    canonical_slug = final_url.rstrip("/").rsplit("/", 1)[-1]
    id_match = re.search(r"-([a-z0-9]{1,4})$", canonical_slug)
    game_id = id_match.group(1) if id_match else None

    intro = re.search(
        r'game-intro__subtitle-platform">(.*?)<.*?game-intro__subtitle-year">\s*-\s*(\d{4})',
        page,
        re.DOTALL,
    )
    main_platform = strip_tags(intro.group(1)) if intro else (vg.get("operatingSystem") or None)
    year = int(intro.group(2)) if intro else None
    if year is None and vg.get("datePublished"):
        try:
            year = int(str(vg["datePublished"])[:4])
        except (TypeError, ValueError):
            year = None

    meta_start = page.find("game-metadatas")
    other_start = page.find("game-metadatas__line--other-releases")
    if 0 <= meta_start < other_start:
        main_fragment = page[meta_start:other_start]
    elif meta_start >= 0:
        main_fragment = page[meta_start:]
    else:
        main_fragment = ""
    fields: dict[str, list[tuple[str, list[str]]]] = {}
    releases: list[dict[str, Any]] = []
    for label, value, links in metadata_lines(main_fragment):
        key = label.lower().strip()
        if key == "released in":
            releases.extend(parse_releases(value))
        else:
            fields.setdefault(key, []).append((value, links))

    comma_split_fields = {"genre", "theme", "perspective", "perspectives"}

    def values_for(*names: str) -> list[str]:
        out: list[str] = []
        for name in names:
            for value, links in fields.get(name, []):
                if links:
                    items = links
                elif name in comma_split_fields:
                    items = [piece.strip() for piece in value.split(",")]
                else:
                    items = [value]
                for item in items:
                    item = item.strip()
                    if item and item not in out:
                        out.append(item)
        return out

    other_releases = []
    tail = page[other_start:] if other_start > 0 else ""
    for platform, body in split_accordions(tail):
        entry: dict[str, Any] = {"platform": platform}
        for label, value, links in metadata_lines(body):
            key = label.lower().strip()
            if key in ("year", "publisher", "developer"):
                entry.setdefault(key, []).extend(links if links else [value])
        other_releases.append(entry)

    rating = vg.get("aggregateRating") or {}
    record = {
        "requested_slug": requested_slug,
        "slug": canonical_slug,
        "canonical_url": final_url,
        "redirected": canonical_slug != requested_slug,
        "game_id": game_id,
        "title": html_module.unescape(str(vg.get("name") or "")).strip() or None,
        "main_platform": main_platform,
        "year": year,
        "rating_value": rating.get("ratingValue"),
        "rating_count": rating.get("ratingCount"),
        "file_size_text": vg.get("fileSize") or None,
        "jsonld_platforms": vg.get("gamePlatform") or [],
        "jsonld_publishers": org_names(vg.get("publisher")),
        "jsonld_developers": org_names(vg.get("author")),
        "jsonld_genres": [html_module.unescape(str(g)).strip() for g in (vg.get("genre") or []) if g],
        "genres": values_for("genre"),
        "themes": values_for("theme"),
        "perspectives": values_for("perspective", "perspectives"),
        "publishers": values_for("publisher"),
        "developers": values_for("developer"),
        "alt_names": [
            strip_tags(m)
            for m in re.findall(r'game-alt-names__name">(.*?)</li>', page, re.DOTALL)
        ],
        "releases": releases,
        "other_releases": other_releases,
        "downloads": parse_downloads(page),
    }
    return record
