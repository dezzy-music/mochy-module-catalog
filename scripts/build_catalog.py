#!/usr/bin/env python3
"""Build a portable module index from the selected repositories."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import re
import struct
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
API = "https://api.github.com/"
MAX_JSON = 2 * 1024 * 1024
MAX_ZIP = 24 * 1024 * 1024
REPO = re.compile(r"[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+")


def fetch(url, limit=MAX_JSON):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError(f"Expected a public HTTPS URL: {url}")
    headers = {"User-Agent": "Mochy-Module-Catalog"}
    if parsed.hostname == "api.github.com":
        headers["Accept"] = "application/vnd.github+json"
        if token := os.environ.get("GITHUB_TOKEN"):
            headers["Authorization"] = f"Bearer {token}"
    for attempt in range(3):
        try:
            with urlopen(Request(url, headers=headers), timeout=18) as response:
                payload = response.read(limit + 1)
            break
        except HTTPError:
            raise
        except OSError:
            # a module that only failed to download must not give way to its older copy
            if attempt == 2:
                raise
    if len(payload) > limit:
        raise ValueError(f"Response too large: {parsed.hostname}")
    return payload


def get_json(url):
    return json.loads(fetch(url))


def optional(call, fallback=None):
    try:
        return call()
    except (URLError, TimeoutError, ValueError, OSError, zipfile.BadZipFile, KeyError, IndexError, struct.error, zlib.error) as error:
        print(f"  {error}", file=sys.stderr)
        return fallback


def readme_details(text, repo_url, raw_base):
    image = None
    for match in re.finditer(r'!\[[^\]]*\]\(([^\s)]+)|<img\b[^>]*\bsrc=["\']([^"\']+)', text, re.I):
        candidate = match[1] or match[2]
        if not re.search(r"shields\.io|badgen|badge|workflow|forthebadge", candidate, re.I):
            image = urljoin(raw_base, candidate)
            if image.startswith("https://"):
                break
            image = None
    paragraph = ""
    cleaned = re.sub(r"<!--.*?-->|<[^>]+>|!\[[^\]]*\]\([^)]+\)", "", text, flags=re.S)
    for block in re.split(r"\n\s*\n", cleaned):
        lines = [part.strip() for part in block.splitlines() if part.strip()]
        if not lines or lines[0].startswith(("#", "[![", "```", "|", ">", "-", "[", "---")):
            continue
        value = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", " ".join(lines))
        if len(value.split()) >= 5:
            paragraph = value[:550]
            break
    return paragraph, image or f"https://opengraph.githubassets.com/catalog/{repo_url}"


LOOK_KEYS = ("look", "player", "players", "lockScreen", "lockScreens", "bar", "mini", "font", "pages", "actions",
             "glass", "floating", "background", "appBackground", "sheet", "menu", "theme")
SKIP_DIRS = {"node_modules", "build", "dist", ".git", "test", "tests"}
# a release note can link zips that were dragged into it instead of attached
BODY_LINK = re.compile(r"https://github\.com/(?:user-attachments/files/\d+|[\w.-]+/[\w.-]+/releases/download/[^\s)\]]+)/[^\s)\]\"'<>]+?\.(?:zip|mochypck)", re.I)


def kind_of(manifest):
    """Same reading the app does of a module's manifest.json: resources say source or lyrics, look keys say theme."""
    if not isinstance(manifest, dict):
        return "other"
    names = set()
    for item in manifest.get("resources") or []:
        name = item.get("name") if isinstance(item, dict) else item
        if isinstance(name, str):
            names.add(name.lower())
    settings = [s for s in manifest.get("settings") or [] if isinstance(s, dict)]
    looks = any(key in manifest for key in LOOK_KEYS) or any(
        s.get("look") or s.get("glass") or any(isinstance(o, dict) and (o.get("look") or o.get("glass")) for o in s.get("options") or [])
        for s in settings)
    if "search" in names:
        return "source"
    if "lyrics" in names:
        return "lyrics"
    if looks:
        return "theme"
    if "audio" in manifest:
        return "other"
    return "other" if names else "source"


def pack_details(data):
    """What a .mochypck brings, its id, name and version, read right after its header (see modules/pack MochyPackCodec)."""
    if data[:4] != b"MPCK":
        return "other", None, None, None
    flags = struct.unpack(">H", data[6:8])[0]
    length = struct.unpack(">I", data[12:16])[0]
    index = data[80:80 + length]
    if flags & 8:
        index = zlib.decompress(index)
    pos = 2

    def text(optional=False):
        nonlocal pos
        size = struct.unpack(">i", index[pos:pos + 4])[0]
        pos += 4
        if size == -1 and optional:
            return None
        pos += size
        return index[pos - size:pos].decode("utf-8", "replace")

    pack_id, name, version = text(), text(), text()
    pos += 4
    text()
    text()
    text(True)
    text(True)
    pos += 8
    mask = struct.unpack(">q", index[pos:pos + 8])[0]
    kind = "source" if mask & 0x1FF else "lyrics" if mask & (1 << 9) else "theme" if mask & (1 << 16) else "other"
    return kind, pack_id, name, version


def zip_manifest(url):
    with zipfile.ZipFile(io.BytesIO(fetch(url, MAX_ZIP))) as archive:
        candidates = [entry for entry in archive.infolist() if entry.filename.rsplit("/", 1)[-1] == "manifest.json"]
        manifest = min(candidates, key=lambda entry: entry.filename.count("/"))
        if manifest.file_size <= MAX_JSON:
            return json.loads(archive.read(manifest))
    return None


def releases_for(repo):
    releases = []
    for page in range(1, 6):
        ordinary = get_json(f"{API}repos/{repo}/releases?per_page=30&page={page}")
        releases.extend(release for release in ordinary if not release.get("draft"))
        if len(ordinary) < 30:
            break
    releases.sort(key=lambda release: release.get("published_at") or "", reverse=True)
    return releases


def readme_text(repo, branch):
    for name in ("README.md", "readme.md", "Readme.md", "README.MD"):
        text = optional(lambda: fetch(f"https://raw.githubusercontent.com/{repo}/{branch}/{name}").decode("utf-8", "replace"))
        if text:
            return text
    return ""


def tree_manifests(repo, branch):
    tree = optional(lambda: get_json(f"{API}repos/{repo}/git/trees/{branch}?recursive=1"), {}) or {}
    paths = [item["path"] for item in tree.get("tree", []) if item.get("type") == "blob"
             and item["path"].rsplit("/", 1)[-1] == "manifest.json"
             and not SKIP_DIRS.intersection(item["path"].split("/")[:-1])]
    return sorted(paths, key=lambda path: (path.count("/"), path))[:24]


# a repo can post each of its modules in a release of its own, so more than the newest one is read
MAX_RELEASES = 12
TRIAL = re.compile(r"(?:^|[-_. ])(?:test|debug)(?:$|[-_. ])", re.I)


def asset_details(link):
    """The asset as the catalog lists it, with the module's own id and version so the app can tell it's already in."""
    name, url = link
    if name.lower().endswith(".mochypck"):
        kind, module_id, label, version = optional(lambda: pack_details(fetch(url, MAX_ZIP)), ("other", None, None, None))
        asset = {"name": name, "url": url, "format": "pack"}
    elif name.lower().endswith(".zip"):
        manifest = optional(lambda: zip_manifest(url))
        if not isinstance(manifest, dict):
            return None
        kind, module_id, label, version = kind_of(manifest), manifest.get("id"), manifest.get("name"), manifest.get("version")
        asset = {"name": name, "url": url, "format": "zip"}
    else:
        return None
    for key, value in (("moduleId", module_id), ("module", label), ("version", version)):
        if value not in (None, ""):
            asset[key] = str(value)
    return asset, kind


def release_assets(releases, kind):
    """Every module the releases hold, each in its newest copy: attached .mochypck or zip with a manifest, or such links in the notes."""
    ordered = sorted((releases or [])[:MAX_RELEASES], key=lambda release: bool(TRIAL.search(release.get("tag_name") or "")))
    linked = []
    for release in ordered:
        links = [(asset["name"], asset["browser_download_url"]) for asset in release.get("assets", [])]
        links += [(urlsplit(url).path.rsplit("/", 1)[-1], url) for url in dict.fromkeys(BODY_LINK.findall(release.get("body") or ""))]
        linked.append(links)
    with ThreadPoolExecutor(max_workers=4) as pool:
        details = [list(pool.map(asset_details, links)) for links in linked]
    found = []
    seen = set()
    for group in details:
        marks = set()
        for asset, asset_kind in filter(None, group):
            own = {str(asset[key]).casefold() for key in ("moduleId", "module") if asset.get(key)}
            # an older copy of a module that's already listed, or one that doesn't say which it is
            if found and seen and (not own or own & seen):
                continue
            found.append(asset)
            marks |= own
            if kind == "other":
                kind = asset_kind
        seen |= marks
        if found and not seen:
            break
    return found, kind


def build_entries(source, previous):
    """One catalog entry for the repo, or one per module when the repo keeps several manifest.json files."""
    repo = source["repo"]
    print(repo, file=sys.stderr)
    owner_name = repo.split("/", 1)[0]
    olds = [entry for key, entry in previous.items() if key[0] == repo.casefold()]
    base = {
        "repo": repo, "name": repo.split("/", 1)[1], "modules": source.get("modules", []),
        "url": f"https://github.com/{repo}", "author": owner_name,
        "authorUrl": f"https://github.com/{owner_name}", "kind": "other", "license": None, "downloads": 0, "stars": 0,
    }
    info = optional(lambda: get_json(f"{API}repos/{repo}"))
    if not info:
        # a repo that doesn't answer stays in the list, marked unavailable
        return [{**entry, "available": False} for entry in olds] or [{**base, "available": False, "assets": []}]
    full = info["full_name"]
    branch = info["default_branch"]
    owner = info["owner"]
    raw = f"https://raw.githubusercontent.com/{full}/{branch}/"
    releases = optional(lambda: releases_for(repo))
    paragraph, image = readme_details(readme_text(full, branch), full, raw)
    common = {
        **base, "name": info["name"], "url": info["html_url"], "description": info.get("description") or "", "readme": paragraph,
        "image": image, "author": owner["login"], "authorUrl": owner["html_url"], "avatar": owner["avatar_url"],
        "stars": info["stargazers_count"], "updatedAt": info.get("pushed_at"),
        "license": (info.get("license") or {}).get("spdx_id"),
        "downloads": sum(asset.get("download_count", 0) for release in releases for asset in release["assets"])
        if releases is not None else max([entry.get("downloads", 0) for entry in olds] or [0]),
    }
    if source.get("manifest"):
        manifests = [(None, source["manifest"])]
    else:
        manifests = [(path, urljoin(raw, path)) for path in tree_manifests(repo, branch)]
    found, kind = release_assets(releases, "other")
    if found:
        return [{**common, "kind": kind, "assets": found, "available": True}]
    entries = []
    for path, url in manifests:
        manifest = optional(lambda: get_json(url))
        usable = isinstance(manifest, dict) and manifest.get("id") and not manifest.get("code")
        label = (manifest or {}).get("name") if isinstance(manifest, dict) else None
        entry = {**common, "kind": kind_of(manifest), "assets": [], "available": False}
        if len(manifests) > 1 or (path and "/" in path):
            entry.update({"path": path.rsplit("/", 1)[0], "name": label or path, "modules": [label or path],
                          "description": (manifest or {}).get("description") or common["description"]})
        if usable:
            entry["assets"] = [{"name": "manifest.json", "url": url, "format": "manifest", "moduleId": str(manifest["id"])}]
            entry["available"] = True
        entries.append(entry)
    if not entries:
        entries.append({**common, "assets": [], "available": False})
    return entries


def write_json(path, value):
    new = json.dumps(value, indent=2, ensure_ascii=False) + "\n"
    if not path.exists() or path.read_text(encoding="utf-8") != new:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(new, encoding="utf-8", newline="\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, help="also write the Android asset copy")
    parser.add_argument("--discover", action="store_true", help="append verified candidates to sources.json for a review PR")
    args = parser.parse_args()
    sources_path = ROOT / "sources.json"
    sources = json.loads(sources_path.read_text(encoding="utf-8"))
    if not all(REPO.fullmatch(source["repo"]) for source in sources):
        parser.error("sources.json contains an invalid owner/repo")
    index_path = ROOT / "catalog.json"
    previous = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
    existing = {source["repo"].casefold() for source in sources}
    last = {(entry["repo"].casefold(), entry.get("path", "")): entry for entry in previous.get("entries", [])}
    with ThreadPoolExecutor(max_workers=8) as pool:
        if args.discover:
            query = urlencode({"q": "topic:mochy-module archived:false", "per_page": 100})
            result = get_json(f"{API}search/repositories?{query}")
            candidates = [{"repo": item["full_name"]} for item in result.get("items", [])
                          if item["full_name"].casefold() not in existing]
            verified = [source for source, entries in zip(candidates, pool.map(lambda s: build_entries(s, {}), candidates))
                        if any(entry["available"] for entry in entries)]
            if verified:
                write_json(sources_path, sources + verified)
            return
        groups = list(pool.map(lambda source: build_entries(source, last), sources))
    entries = [entry for group in groups for entry in group]
    entries.sort(key=lambda entry: (-entry["downloads"], entry["repo"].casefold(), entry.get("path", "")))
    repository = os.environ.get("GITHUB_REPOSITORY", "dezzy-music/mochy-module-catalog")
    owner, _, name = repository.partition("/")
    result = {"version": 1, "name": name, "owner": owner, "entries": entries}
    write_json(index_path, result)
    if args.assets:
        write_json(args.assets, result)


if __name__ == "__main__":
    main()
