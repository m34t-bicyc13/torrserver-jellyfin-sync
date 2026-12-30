from __future__ import annotations
import json, os, re, sys, time
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse
from urllib.request import Request, urlopen

TS_API = os.environ.get("TORRSERVER_API_URL", "http://127.0.0.1:8090").rstrip("/")
TS_PUBLIC = (os.environ.get("TORRSERVER_PUBLIC_URL") or TS_API).rstrip("/")
JF_URL = os.environ.get("JELLYFIN_URL", "http://127.0.0.1:8096").rstrip("/")
JF_KEY = os.environ.get("JELLYFIN_API_KEY", "").strip()
OUT_DIR = Path(os.environ.get("OUT_DIR", "/torrserver"))
CACHE_FILE = OUT_DIR / ".torrserver_cache.json"
INTERVAL = int(os.environ.get("POLL_INTERVAL", "15"))

VIDEO_EXT = {".mkv", ".mp4", ".avi", ".ts", ".m2ts", ".mov", ".webm", ".m4v", ".mpg", ".mpeg"}


def clean(name: str) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", name).strip(" .")
    s = re.sub(r"\s+", " ", s)
    return s[:160] or "untitled"


def ts_post(payload: dict, timeout: int = 10):
    req = Request(
        f"{TS_API}/torrents",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        return json.loads(raw.decode("utf-8")) if raw else None


def fetch_m3u_files(infohash: str) -> list[tuple[int, str]]:
    try:
        with urlopen(f"{TS_API}/stream/file.m3u?link={infohash}&m3u", timeout=12) as resp:
            text = resp.read().decode("utf-8", "replace")
    finally:
        try:
            ts_post({"action": "drop", "hash": infohash}, timeout=5)
        except Exception:
            pass

    files: list[tuple[int, str]] = []
    last_label = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF"):
            last_label = line.split(",", 1)[1].strip() if "," in line else ""
        elif line and not line.startswith("#"):
            parsed = urlparse(line)
            qs = parse_qs(parsed.query)
            idx = int(qs.get("index", ["1"])[0])
            name = last_label or unquote(Path(parsed.path).name)
            ext = Path(name).suffix.lower()
            if ext in VIDEO_EXT and "sample" not in name.lower():
                files.append((idx, name))
            last_label = ""
    return files


def extract_inline_files(t: dict, data_obj: dict) -> list[tuple[int, str]]:
    raw = t.get("file_stats") or (data_obj.get("TorrServer") or {}).get("Files") or []
    out: list[tuple[int, str]] = []
    for f in raw:
        path = f.get("path") or ""
        size = int(f.get("length") or 0)
        if Path(path).suffix.lower() in VIDEO_EXT and not ("sample" in Path(path).name.lower() and size < 100_000_000):
            out.append((int(f["id"]), path))
    return out


def build_folder_name(t: dict, data_obj: dict) -> str:
    movie = data_obj.get("movie") if isinstance(data_obj.get("movie"), dict) else None
    if movie:
        base = movie.get("title") or movie.get("name") or movie.get("original_title") or movie.get("original_name")
        year = (movie.get("release_date") or movie.get("first_air_date") or "")[:4]
        tmdb_id = movie.get("id")
        if base:
            parts = [clean(str(base))]
            if re.fullmatch(r"\d{4}", year):
                parts.append(f"({year})")
            if tmdb_id:
                parts.append(f"[tmdbid-{tmdb_id}]")
            return " ".join(parts)

    raw_title = re.sub(r"^\s*\[[^\]]+\]\s*", "", t.get("title") or "").strip()
    year_m = re.search(r"\b(19\d{2}|20\d{2})\b", raw_title)
    short = re.split(r"\s*/\s*|\s*[\(\[]", raw_title, maxsplit=1)[0].strip() or raw_title
    name = clean(short)
    if year_m and year_m.group(1) not in name:
        name = f"{name} ({year_m.group(1)})"
    return name


def detect_single_season(title: str) -> int | None:
    if re.search(r"(?i)\d+\s*[-–]\s*\d+\s*сезон|сезон\w*\s*\d+\s*[-–]\s*\d+", title):
        return None
    m = re.search(r"(?i)(?:сезон[:\s]+(\d{1,2})\b|\b(\d{1,2})\s*сезон\b)", title)
    if not m:
        return None
    num = int(m.group(1) or m.group(2))
    return num if 0 < num <= 50 else None


def load_cache() -> dict:
    if CACHE_FILE.exists():
        try:
            return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_cache(cache: dict) -> None:
    CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")


def refresh_jellyfin() -> None:
    if not JF_KEY:
        return
    req = Request(f"{JF_URL}/Library/Refresh", data=b"", headers={"Authorization": f'MediaBrowser Token="{JF_KEY}"'}, method="POST")
    with urlopen(req, timeout=10) as resp:
        resp.read()


def sync_once() -> tuple[bool, int, int]:
    torrents = ts_post({"action": "list"}) or []
    cache = load_cache()
    cache_dirty = False
    now = time.time()
    active_hashes = set()
    expected: dict[Path, str] = {}

    for t in torrents:
        h = (t.get("hash") or "").strip().lower()
        if not h:
            continue
        active_hashes.add(h)
        try:
            data_obj = json.loads(t["data"]) if t.get("data") else {}
        except Exception:
            data_obj = {}

        vfiles = extract_inline_files(t, data_obj)
        if not vfiles:
            entry = cache.get(h)
            if entry and entry.get("files"):
                vfiles = [(int(fid), name) for fid, name in entry["files"]]
            elif not entry or (now - float(entry.get("failed_at", 0))) > 600:
                try:
                    vfiles = fetch_m3u_files(h)
                    cache[h] = {"files": vfiles, "ts": int(now)} if vfiles else {"failed_at": int(now)}
                except Exception as e:
                    print(f"Skip {h[:8]} ({(t.get('title') or '')[:40]}): {e}", flush=True)
                    cache[h] = {"failed_at": int(now)}
                    vfiles = []
                cache_dirty = True

        if not vfiles:
            continue

        cat = (t.get("category") or "").lower()
        is_show = cat in {"tv", "multtv", "series"} or len(vfiles) > 1
        bucket = "shows" if is_show else "movies"
        folder = build_folder_name(t, data_obj)
        season_hint = detect_single_season(t.get("title") or "") if is_show else None

        for fid, raw_path in vfiles:
            parts = [clean(p) for p in Path(raw_path).parts if p not in ("", ".", "..", "/")]
            if not parts:
                continue
            orig_name = Path(raw_path).name
            stem = Path(parts[-1]).stem
            rel_subdirs = parts[1:-1] if len(parts) > 2 else []
            if is_show and season_hint and not rel_subdirs and not re.search(r"(?i)\bS\d{1,2}E\d{1,3}\b", stem):
                rel_subdirs = [f"Season {season_hint:02d}"]
            # Добавляем префикс хеша при коллизии нескольких раздач одного фильма/серии
            dst = OUT_DIR / bucket / folder / Path(*rel_subdirs) / f"{stem}.strm"
            if dst in expected:
                dst = dst.with_name(f"{stem} [{h[:6]}].strm")
            url = f"{TS_PUBLIC}/stream/{quote(orig_name)}?link={h}&index={fid}&play"
            expected[dst] = url

    # Чистим кэш от удалённых из TorrServer торрентов
    for old_h in list(cache.keys()):
        if old_h not in active_hashes:
            del cache[old_h]
            cache_dirty = True
    if cache_dirty:
        save_cache(cache)

    changed = False
    for dst, url in expected.items():
        if not dst.exists() or dst.read_text(encoding="utf-8").strip() != url:
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(url + "\n", encoding="utf-8")
            changed = True

    if OUT_DIR.exists():
        for existing in list(OUT_DIR.rglob("*.strm")):
            if existing not in expected:
                existing.unlink(missing_ok=True)
                changed = True
        for d in sorted(OUT_DIR.rglob("*"), reverse=True):
            if d.is_dir() and d.name not in ("movies", "shows"):
                try:
                    d.rmdir()
                except OSError:
                    pass

    return changed, len(torrents), len(expected)


def main():
    (OUT_DIR / "movies").mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "shows").mkdir(parents=True, exist_ok=True)
    if "--once" in sys.argv:
        changed, n_torr, n_strm = sync_once()
        print(f"DONE: torrents={n_torr}, strm={n_strm}, changed={changed}", flush=True)
        if changed:
            refresh_jellyfin()
        return

    print(f"torrserver-sync started: {TS_API} -> {OUT_DIR}", flush=True)
    while True:
        try:
            changed, n_torr, n_strm = sync_once()
            if changed:
                print(f"Synced {n_strm} .strm ({n_torr} torrents), refreshing Jellyfin...", flush=True)
                refresh_jellyfin()
        except Exception as e:
            print(f"Sync error: {e}", flush=True)
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
