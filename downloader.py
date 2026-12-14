import argparse
import sys
import json
import os
import re
import urllib.parse
import urllib.request
import yt_dlp
import threading
import time
from enum import IntEnum

DOWNLOAD_DIR = os.path.expanduser("~/Downloads/EveryDL/")

OUTTMPL = os.path.join(DOWNLOAD_DIR, "%(title)s.%(ext)s")

_paused = threading.Event()
_skip = threading.Event()

def _strip_ansi(s: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", s or "").strip()

def _ffmpeg_dir():
    # Frozen exe: _MEIPASS holds bundled ffmpeg + ffprobe
    # (ffmpeg.exe/ffprobe.exe on Windows, ffmpeg/ffprobe on Linux).
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", "")
        if base:
            if sys.platform != "win32":
                for name in ("ffmpeg", "ffprobe"):
                    try:
                        p = os.path.join(base, name)
                        if os.path.exists(p):
                            os.chmod(p, 0o755)
                    except Exception:
                        continue
            return base
        return None
    # Dev: look next to downloader.py, then cwd. Repo root has
    # ffmpeg(.exe)/ffprobe(.exe) (gitignored) so PATH setup is not needed.
    for d in (os.path.dirname(os.path.abspath(__file__)), os.getcwd()):
        try:
            if os.path.exists(os.path.join(d, "ffmpeg.exe")) or os.path.exists(os.path.join(d, "ffmpeg")):
                return d
        except Exception:
            continue
    return None

class _SkipItem(Exception):
    pass

def progress_hook(d):
    if d["status"] == "downloading":
        percent = re.sub(r"\x1b\[[0-9;]*m", "", d.get("_percent_str", "N/A")).strip()
        eta = re.sub(r"\x1b\[[0-9;]*m", "", d.get("_eta_str", "N/A")).strip()
        speed = re.sub(r"\x1b\[[0-9;]*m", "", d.get("_speed_str", "N/A")).strip()
        downloaded = re.sub(r"\x1b\[[0-9;]*m", "", d.get("_downloaded_bytes_str", "")).strip()
        total = re.sub(r"\x1b\[[0-9;]*m", "", d.get("_total_bytes_str", "") or d.get("_total_bytes_estimate_str", "")).strip()
        size = f"{downloaded}/{total}" if downloaded and total else ""
        line = f"\r{percent} | ETA: {eta} | Speed: {speed}"
        if size:
            line += f" | Size: {size}"
        print(line, end="", flush=True)

    elif d["status"] == "finished":
        print("\nDownload Done")

def is_spotify(url):
    return "open.spotify.com" in url

def is_url(text):
    t = text.strip().lower()
    if "://" in t or t.startswith("www.") or "open.spotify.com" in t:
        return True
    # Bare domains without scheme (youtube.com/watch, youtu.be/..., etc.)
    for dom in ("youtube.com", "youtu.be", "tiktok.com", "instagram.com",
                "soundcloud.com", "x.com", "twitter.com", "facebook.com",
                "twitch.tv", "vimeo.com"):
        if dom in t and ("/" in t or t == dom):
            return True
    # Generic domain-like paste (example.com/abc) — has dot + slash, no spaces.
    if " " not in t and "." in t and "/" in t:
        return True
    return False

def parse_queue(text):
    seen = []
    for part in re.split(r"[;\n]", text):
        item = part.strip()
        if item and item not in seen:
            seen.append(item)
    return seen

def resolve_spotify(url):
    # No DRM bypass. Get public title via oEmbed, then search YouTube.
    oembed = "https://open.spotify.com/oembed?url=" + urllib.parse.quote(url)
    with urllib.request.urlopen(oembed, timeout=10) as r:
        data = json.loads(r.read().decode())
    title = data.get("title", "")
    author = data.get("author_name", "")
    query = f"{author} - {title}".strip(" -")
    print(f"Spotify -> searching YouTube for: {query}")
    return f"ytsearch1:{query}"


def get_opts(mode, hook=None, subs=False, chapters=False, thumbnail=False, audio_quality="192"):
    opts = {
        "outtmpl": OUTTMPL,
        "progress_hooks": [hook or progress_hook],
        "noprogress": True,
        "noplaylist": True,
    }
    _ffdir = _ffmpeg_dir()
    if _ffdir:
        opts["ffmpeg_location"] = _ffdir

    postprocessors = []
    
    if mode == "audio":
        opts["format"] = "bestaudio/best"
        postprocessors.append({
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": audio_quality,
        })
    elif mode == "1080p":
        opts.update({
            "format": "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
            "merge_output_format": "mp4",
        })
    elif mode == "480p":
        opts.update({
            "format": "bestvideo[height<=480]+bestaudio/best[height<=480]/best",
            "merge_output_format": "mp4",
        })
    elif mode == "720p":
        opts.update({
            "format": "bestvideo[height<=720]+bestaudio/best[height<=720]/best",
            "merge_output_format": "mp4",
        })
    else:
        opts.update({
            "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
            "merge_output_format": "mp4",
        })

    if subs:
        opts["writesubtitles"] = True
        opts["writeautomaticsub"] = True
        opts["subtitleslangs"] = ["en"]
        opts["subtitlesformat"] = "best"
        postprocessors.append({
            "key": "FFmpegEmbedSubtitle",
        })
    if chapters:
        postprocessors.append({
            "key": "FFmpegMetadata",
            "add_chapters": True,
        })
    if thumbnail:
        opts["writethumbnail"] = True
        postprocessors.append({
            "key": "FFmpegThumbnailsConvertor",
            "format": "jpg",
        })
        postprocessors.append({
            "key": "EmbedThumbnail",
            "already_have_thumbnail": False,
        })
    if postprocessors:
        opts["postprocessors"] = postprocessors

    return opts

class DownloadResult(IntEnum):
    SUCCESS = 0
    FAILED = 1
    SKIPPED = 2

def _report_failure(hook, message: str) -> None:
    if not hook:
        return
    try:
        hook({"status": "error", "error": message})
    except Exception:
        pass

def _build_checked_hook(hook, cancel_event):
    def checked_hook(data):
        while _paused.is_set() and not (cancel_event and cancel_event.is_set()):
            time.sleep(0.2)
        if cancel_event and cancel_event.is_set():
            raise Exception("Download cancelled")
        if _skip.is_set():
            raise _SkipItem()
        (hook or progress_hook)(data)
    return checked_hook

def download(url, mode, hook=None, cancel_event=None, subs=False, chapters=False, thumbnail=False, audio_quality="192"):
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)

    if is_spotify(url):
        try:
            url = resolve_spotify(url)
        except Exception as e:
            err = _strip_ansi(str(e)) or e.__class__.__name__
            _report_failure(hook, f"Spotify lookup failed: {err}")
            print(f"\nCould not read Spotify link: {err}")
            return DownloadResult.FAILED

    try:
        checked_hook = _build_checked_hook(hook, cancel_event)
        extractor_logged = False

        def hook_with_extractor(data):
            nonlocal extractor_logged
            if not extractor_logged:
                info = data.get("info_dict") or {}
                extractor = info.get("extractor") or info.get("extractor_key")
                if extractor:
                    extractor_logged = True
                    _note(hook, {"status": "extractor", "extractor": extractor},
                          f"Using extractor: {extractor}")
            checked_hook(data)

        opts = get_opts(mode, hook_with_extractor, subs, chapters, thumbnail, audio_quality)
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.extract_info(url, download=True)
            return DownloadResult.SUCCESS

    except _SkipItem:
        return DownloadResult.SKIPPED

    except Exception as e:
        err = _strip_ansi(str(e)) or e.__class__.__name__
        _report_failure(hook, err)
        print(f"\nDownload Failed: {err}")
        return DownloadResult.FAILED


def is_spotify_playlist(url):
    if "open.spotify.com" not in url:
        return False
    parts = urllib.parse.urlparse(url).path.strip("/").split("/")
    return len(parts) >= 2 and parts[0] in ("playlist", "album")


def get_spotify_playlist_entries(url, limit=100):
    parts = urllib.parse.urlparse(url).path.strip("/").split("/")
    kind, spotify_id = parts[0], parts[1]
    embed = f"https://open.spotify.com/embed/{kind}/{spotify_id}"
    req = urllib.request.Request(embed, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        html = r.read().decode("utf-8", errors="replace")
    text = re.sub(r"<[^>]+>", "|", html)
    entries = []
    expected = 1
    for m in re.finditer(r"(\d{1,4})\|{2,}([^|]*?)\|{2,}([^|]*?)\|{2,}(\d{1,3}:\d{2})", text):
        number, title, artist = int(m.group(1)), m.group(2).strip(), m.group(3).strip()
        if number != expected or not title:
            continue
        expected += 1
        query = f"{artist} - {title}".strip(" -") if artist else title
        entries.append({"title": query, "url": f"ytsearch1:{query}"})
        if len(entries) >= limit:
            break
    return entries


def get_playlist_entries(url):
    if is_spotify_playlist(url):
        try:
            return get_spotify_playlist_entries(url) or None
        except Exception as e:
            print(f"\nCould not read Spotify playlist: {e}")
            return None
    try:
        opts = {
            "extract_flat": True,
            "skip_download": True,
            "quiet": True,
            "playlistend": 100,
        }

        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)

        entries = info.get("entries")

        if not entries:
            return None

        return [
            {
                "title": entry.get("title", "Unknown title"),
                "url": entry.get("url") or entry.get("webpage_url"),
            }
            for entry in entries
            if entry
        ]
    except Exception:
        return None   

def search_entries(query, limit=5):
    try:
        opts = {
            "extract_flat": True,
            "skip_download": True,
            "quiet": True,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)

        entries = info.get("entries")

        if not entries:
            return None

        return [
            {
                "title": entry.get("title", "Unknown title"),
                "url": entry.get("url") or entry.get("webpage_url"),
            }
            for entry in entries
            if entry
        ]
    except Exception:
        return None

def _note(hook, data, text):
    if hook:
        try:
            hook(data)
        except Exception:
            pass
    else:
        print(text)


def _note_summary(hook, succeeded, failed, skipped):
    _note(hook, {
        "status": "playlist_summary",
        "succeeded": succeeded,
        "failed": failed,
        "skipped": skipped,},
        f"\nSummary: {succeeded} succeeded, {failed} failed, {skipped} skipped.")


def download_selection(url, mode, hook, indices, entries=None, cancel_event=None, subs=False, chapters=False, thumbnail=False, audio_quality="192", summary=True):
    if entries is None:
        entries = get_playlist_entries(url)
    if not entries:
        _note(hook, {"status": "playlist_empty"},
              "Not a playlist or empty playlist.")
        return 1

    valid = [i for i in indices if 0 <= i < len(entries)]
    if not valid:
        _note(hook, {"status": "playlist_empty"},
              "No valid video numbers selected.")
        return 1

    succeeded = []
    skipped = []
    failures = []

    for number, index in enumerate(valid, start=1):
        if cancel_event and cancel_event.is_set():
            return 1

        _skip.clear()
        
        entry = entries[index]
        title = entry.get("title", "Unknown title")

        _note(hook, {
            "status": "playlist_item",
            "title": title,
            "number": number,
            "total": len(valid),
        }, f"\nVideo {number}/{len(valid)}: {title}")

        video_url = entry.get("url")
        if video_url and re.match(r"^[A-Za-z0-9_-]{11}$", video_url):
            video_url = f"https://www.youtube.com/watch?v={video_url}"

        result = download(video_url, mode, hook, cancel_event, subs, chapters, thumbnail, audio_quality)
        if cancel_event and cancel_event.is_set():
            return 1
        _skip.clear()

        if result == 2:
            skipped.append(title)
            _note(hook, {
                "status": "playlist_item_skipped",
                "title": title,},
                f"Skipped: {title}")
            continue

        if result != 0:
            failures.append(title)
            _note(hook, {
                "status": "playlist_item_failed",
                "title": title,},
                f"Failed: {title}")
            continue

        succeeded.append(title)

    if summary:
        _note_summary(hook, len(succeeded), len(failures), len(skipped))

    if failures:
        return 1
    return 0

def download_queue(urls, mode, hook, cancel_event=None, subs=False, chapters=False, thumbnail=False, audio_quality="192"):
    succeeded = []
    skipped = []
    failures = []

    for number, item in enumerate(urls, start=1):
        if cancel_event and cancel_event.is_set():
            return 1

        _skip.clear()

        _note(hook, {
            "status": "playlist_item",
            "title": item,
            "number": number,
            "total": len(urls),
            }, f"\nItem {number}/{len(urls)}: {item}")

        if not is_url(item):
            entries = search_entries(item, 5)
            if not entries:
                failures.append(item)
                _note(hook, {
                    "status": "playlist_item_failed",
                    "title": item,},
                    f"Failed: {item}")
                continue

            video_url = entries[0].get("url")
            if video_url and re.match(r"^[A-Za-z0-9_-]{11}$", video_url):
                video_url = f"https://www.youtube.com/watch?v={video_url}"
            result = download(video_url, mode, hook, cancel_event, subs, chapters, thumbnail, audio_quality)
        else:
            p1 = get_playlist_entries(item)
            if p1:
                result = download_selection(item, mode, hook, list(range(len(p1))), p1, cancel_event, subs, chapters, thumbnail, audio_quality, summary=False)
            else:
                result = download(item, mode, hook, cancel_event, subs, chapters, thumbnail, audio_quality)
        if cancel_event and cancel_event.is_set():
            return 1
        _skip.clear()

        if result == 2:
            skipped.append(item)
            _note(hook, {
                "status": "playlist_item_skipped",
                "title": item,},
                f"Skipped: {item}")
            continue

        if result != 0:
            failures.append(item)
            _note(hook, {
                "status": "playlist_item_failed",
                "title": item,},
                f"Failed: {item}")
            continue

        succeeded.append(item)

    _note_summary(hook, len(succeeded), len(failures), len(skipped))

    if failures:
        return 1
    return 0


def parse_indices(text, count):
    indices = []
    for token in (text or "").split(","):
        t = token.strip()
        if not t:
            continue
        if "-" in t:
            a, _, b = t.partition("-")
            try:
                lo = (int(a.strip()) - 1)
                hi = (int(b.strip()) - 1)
            
            except ValueError:
                continue

            if lo > hi or lo < 0 or lo >= count:
                continue
            for i in range(max(lo, 0), min(hi, count - 1) +1):
                if i not in indices:
                    indices.append(i)

        else:
            try:
                i = int(t) - 1
            except ValueError:
                continue
            if 0 <= i < count and i not in indices:
                indices.append(i)
    return indices

def _parse_pick(pick, count):
    return parse_indices(pick, count)


def main():
    parser = argparse.ArgumentParser(description="EveryDL engine test")
    parser.add_argument("url", help="Video URL to download, or a search query")
    parser.add_argument("--audio", action="store_true", help="Download as mp3 instead of mp4")
    parser.add_argument("--720p", dest="s720p", action="store_true", help="Cap video at 720p")
    parser.add_argument("--1080p", dest="s1080p", action="store_true", help="Cap video at 1080p")
    parser.add_argument("--480p", dest="s480p", action="store_true", help="Cap video at 480p")
    parser.add_argument("--subs", action="store_true", help="Embed English subtitles if available (manual + auto-generated)")
    parser.add_argument("--chapters", action="store_true", help="Embed chapters/metadata if available")
    parser.add_argument("--thumbnail", action="store_true", help="Embed thumbnail/cover art")
    parser.add_argument("--audio-quality", default="192", choices=["128", "192", "320"], help="MP3 bitrate when using --audio")
    parser.add_argument("--all", dest="all_videos", action="store_true", help="Download all playlist videos (capped)")
    parser.add_argument("--pick", default=None, help='Playlist picks, e.g. "1,3,5"')
    args = parser.parse_args()
    if args.audio:
        mode = "audio"
    elif args.s720p:
        mode = "720p"
    elif args.s1080p:
        mode = "1080p"
    elif args.s480p:
        mode = "480p"
    else:
        mode = "video"

    if ";" in args.url or "\n" in args.url:
        return download_queue(parse_queue(args.url), mode, None, None, args.subs, args.chapters, args.thumbnail, args.audio_quality)
    if not is_url(args.url):
        entries = search_entries(args.url)

        if not entries:
            print("No results found.")
            return 1
        for n, e in enumerate(entries, start=1):
            print(f"{n}. {e.get('title', 'Unknown title')}")
        indices = _parse_pick(args.pick, len(entries)) if args.pick else [0]
        return download_selection(args.url, mode, None, indices, entries, None, args.subs, args.chapters, args.thumbnail, args.audio_quality)
    if args.all_videos or args.pick:
        entries = get_playlist_entries(args.url)
        if not entries:
            print("Not a playlist or empty playlist.")
            return 1
        for n, e in enumerate(entries, start=1):
            print(f"{n}. {e.get('title', 'Unknown title')}")
        if args.all_videos:
            indices = list(range(len(entries)))
        else:
            indices = _parse_pick(args.pick, len(entries))
        return download_selection(args.url, mode, None, indices, entries, None, args.subs, args.chapters, args.thumbnail, args.audio_quality)
    return download(args.url, mode, None, None, args.subs, args.chapters, args.thumbnail, args.audio_quality)
 
if __name__ == "__main__":
    main()    

