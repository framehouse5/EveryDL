import asyncio, os, pyperclip, re, threading, subprocess, shutil, sys, time
from textual import events
from textual.app import ComposeResult, App
from textual.binding import Binding
from textual.widgets import Select, Log, Button, Input, Header, Footer, Static, Label, Checkbox
from textual.containers import Horizontal, Vertical, VerticalScroll
from downloader import download, get_playlist_entries, download_selection, _paused, _skip, search_entries, is_url, parse_queue, download_queue, parse_indices, DOWNLOAD_DIR
from textual.screen import ModalScreen

class PlaylistModal(ModalScreen):
    BINDINGS = [("escape", "close", "Close")]

    def __init__(self, entries, title=None):
        super().__init__()
        self.entries = entries
        self.title_text = title or f"Playlist: {len(entries)} videos"

    def action_close(self):
        self.dismiss(None)

    def compose(self):
        listing = "\n".join(
            f"{n}. {e.get('title', 'Unknown title')}"
            for n, e in enumerate(self.entries, start=1)
        )

        with Vertical(id="dialog"):
            yield Label(self.title_text, id="dlg-title")

            with VerticalScroll(id="dlg-list"):
                yield Label(listing, id="dlg-items")

            yield Button("Latest only", id="first")
            yield Button(f"All {len(self.entries)}", id="all")

            yield Input(
                placeholder="e.g. 1-5, 8, 16-21",
                id="selection"
            )

            yield Button("Download selected", id="selected")
            yield Button("Cancel", id="cancel")
            yield Button("Close", id="close")

    def on_button_pressed(self, event):
        if event.button.id == "first":
            self.dismiss([0])
        elif event.button.id == "all":
            self.dismiss(list(range(len(self.entries))))

        elif event.button.id == "selected":
            text = self.query_one("#selection", Input).value
            indices = parse_indices(text, len(self.entries))
            if indices:
                self.dismiss(indices)
            else:
                self.dismiss("invalid")

        elif event.button.id == "cancel":
            self.dismiss(None)
        elif event.button.id == "close":
            self.dismiss(None)

class _DownloadAborted(Exception):
    pass

class EveryDL(App):
    CSS = """
    Screen {
      align: center top; 
      }
    #hero {
      width: 80%;
      height: auto;
      text-align: center;
      margin: 1 0;
      text-style: bold;
    }
    #url {
      width: 1fr;
      margin: 1 0; 
    }
    #row {
      width: 80%;
      height: auto;
      margin: 1 0;
    }
    #paste {
      width: 12;
      margin: 1 0 1 1;
    }
    #actions {
      width: 80%;
      height: auto;
      margin: 0 0 1 0;
      align: center middle;
    }
    #log {
      width: 80%;
      height: 10; 
    }
    #controls {
    width: 80%;
    height: auto;
    margin: 1 0;
    align: center middle;
    }
    #barrow {
      width: 80%;
      height: auto;
      margin: 1 0;
    }
    #bar {
      width: 1fr;
      min-width: 0;
      height: 1;
      text-style: bold;
      overflow: hidden;
    }
    #pct {
      width: 48;
      height: 1;
      text-align: right;
      text-style: bold;
    }
    PlaylistModal {
      align: center middle;
    }
    #dialog {
      width: 70%;
      max-width: 80;
      height: auto;
      max-height: 80%;
      background: $surface;
      border: thick $primary;
      padding: 1 2;
    }
    #dlg-title {
      width: 100%;
      text-align: center;
      text-style: bold;
      margin-bottom: 1;
    }
    #dlg-list {
      width: 100%;
      height: 10;
      margin-bottom: 1;
    }
    #dlg-items {
      width: 100%;
      text-align: left;
    }
    #dialog Button, #dialog Input {
      width: 100%;
      margin: 0 0 1 0;
    }
    #mode {
      width: 80%;
      margin: 0 0 1 0;
    }
    #quality {
        width: 80%;
        margin: 0 0 1 0;
    }
    #toggles {
    width: 80%;
    height: auto;
    margin: 0 0 1 0;
    }
    #logactions {
    width: 80%;
    height: auto;
    margin: 0 0 1 0;
    align: center middle;
    }
"""

    _last_logged: float = -10.0
    _progress_files: dict = {}
    _last_pct: float = 0.0
    _last_eta: str = "--:--"
    _last_speed: str = ""
    _last_done: str = ""
    _last_error: str = ""
    _is_playlist = False
    _active_files: list = []
    _started_at: float = 0.0

    BAR_WIDTH = 200

    _FF_SUFFIX = re.compile(r"\.f\d+(?:-[a-z0-9]+)?$")

    def _bar_width(self) -> int:
        try:
            screen_width = self.screen.size.width
        except Exception:
            screen_width = 0
        if not screen_width:
            return 60
        return max(20, min(EveryDL.BAR_WIDTH, int(screen_width * 0.8) - 50))

    @staticmethod
    def _render_bar(percentage: float, width: int) -> str:
        filled = int(round(percentage / 100 * width))
        filled = max(0, min(width, filled))
        return f"[cyan]{'█' * filled}[/][dim]{'░' * (width - filled)}[/]"

    def _paint_bar(self, percentage: float, eta: str = "", speed: str = "", done: str = "") -> None:
        width = self._bar_width()
        self.query_one("#bar", Static).update(self._render_bar(percentage, width))
        self.query_one("#pct", Static).update(self._render_pct(percentage, eta, speed, done))
        self._last_pct = percentage
        self._last_eta = eta
        self._last_done = done
        self._last_speed = speed

    @staticmethod
    def _clean(s: str) -> str:
        return re.sub(r"\x1b\[[0-9;]*m", "", s or "").strip()

    @staticmethod
    def _final_paths(files):
        out, seen = [], set()
        for f in files:
            base, ext = os.path.splitext(f)
            stem = EveryDL._FF_SUFFIX.sub("", base)
            found = next((p for p in (f"{stem}.mp4", f"{stem}.mp3") if os.path.exists(p)), None)
            cand = found or base + ext
            key = os.path.normcase(os.path.splitext(cand)[0])
            if key not in seen:
                seen.add(key)
                out.append(cand)
        return out
    
    @staticmethod
    def _render_pct(percentage: float, eta: str = "", speed: str = "", done: str = "") -> str:
        text = f"{percentage:5.1f}% {EveryDL._clean(eta)}"
        if speed:
            text += f" [{speed}]"
        if done:
            text += f" ({done})"
        return text

    @staticmethod
    def _human_bytes(n: float) -> str:
        for unit in ("B", "KiB", "MiB", "GiB"):
            if n < 1024 or unit == "GiB":
                return f"{n:.2f}{unit}"
            n /= 1024

    def compose(self) -> ComposeResult:
        yield Header()

        yield Static("[bold white]Every[/][bold purple]DL[/]", id="hero")

        yield Horizontal(
            Input(placeholder="Paste URLs or type to search... (Separate using ;)", id="url"),
            Button("Paste", id="paste"),
            id="row"
        )

        yield Select(
            [
                ("Best available quality", "video"),
                ("1080p quality", "1080p"),
                ("720p quality", "720p"),
                ("480p quality", "480p"),
                ("Extract audio (MP3)", "audio"),
            ],
            value="video",
            id="mode",
        )

        yield Select(
            [("128 kbps", "128"), ("192 kbps", "192"), ("320 kbps", "320")],
            value="192",
            id="quality",
            disabled=True,
        )

        yield Horizontal(
            Checkbox("Embed subtitles (incl. auto)", False, id="subs"),
            Checkbox("Embed chapters", False, id="chapters"),
            Checkbox("Embed thumbnail", False, id="thumb"),
            id="toggles",
        )

        yield Horizontal(
            Button("Start Download", id="go"),
            Button("Exit", id="quit"),
            id="actions"
        )

        yield Horizontal(
            Static(self._render_bar(0.0, 60), id="bar"),
            Static(self._render_pct(0.0, eta="--:--"), id="pct"),
            id="barrow",
        )
        yield Log(id="log")

        yield Horizontal(
            Button("Copy Log", id="copylog"),
            Button("Clear Log", id="clearlog"),
            Button("Open Folder", id="openfolder"),
            id="logactions"
        )

        yield Horizontal(
            Button("Pause", id="pause", disabled=True),
            Button("Stop", id="stop", disabled=True),
            Button("Skip", id="skip", disabled=True),
            id="controls",
        )

        yield Footer()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "url":
            self.query_one("#go", Button).press()

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "mode":
            self.query_one("#quality", Select).disabled = event.value != "audio"

    def action_paste_clipboard(self) -> None:
        log = self.query_one("#log", Log)
        try:
            clipboard = pyperclip.paste().strip()
        except Exception:
            clipboard = ""

        if clipboard:
            self.query_one("#url", Input).value = clipboard
            log.write_line("Pasted from clipboard")
        else:
            log.write_line("Clipboard empty")

    def action_toggle_pause(self) -> None:
        pause_button = self.query_one("#pause", Button)
        if pause_button.disabled:
            return
        log = self.query_one("#log", Log)
        if _paused.is_set():
            _paused.clear()
            pause_button.label = "Pause"
            log.write_line("Resumed")
        else:
            _paused.set()
            pause_button.label = "Unpause"
            log.write_line("Paused")

    def action_stop_download(self) -> None:
        if self.query_one("#stop", Button).disabled:
            return
        log = self.query_one("#log", Log)
        self._cancel_download.set()
        _paused.clear()
        _skip.clear()
        self.query_one("#pause", Button).disabled = True
        self.query_one("#skip", Button).disabled = True
        self.query_one("#stop", Button).disabled = True
        log.write_line("Stopping download...")

    def action_skip_item(self) -> None:
        if self.query_one("#skip", Button).disabled:
            return
        if self._is_playlist:
            _skip.set()
            self.query_one("#log", Log).write_line("Skipping current item...")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        log = self.query_one("#log", Log)

        if event.button.id == "paste":
            self.action_paste_clipboard()
            return

        if event.button.id == "copylog":
            try:
                text = "\n".join(s.text for s in log.lines)
                if not text.strip():
                    log.write_line("Log empty, nothing to copy")
                else:
                    pyperclip.copy(text)
                    log.write_line(f"Log copied ({len(log.lines)} lines)")
            except Exception as e:
                log.write_line(f"Failed to copy log: {e}")
            return

        if event.button.id == "clearlog":
            log.clear()
            log.write_line("Log cleared")
            return
 
        if event.button.id == "openfolder":
            try:
                target = os.path.normpath(DOWNLOAD_DIR)
                if os.path.exists(target) and not os.path.isdir(target):
                    raise NotADirectoryError(f"{target} is a file, not a folder")
                os.makedirs(target, exist_ok=True)
                if sys.platform == "win32":
                    subprocess.Popen(["explorer", target])
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", target])
                else:
                    opener = shutil.which("xdg-open")
                    if opener:
                        subprocess.Popen([opener, target])
                    else:
                        raise FileNotFoundError("xdg-open not found (install xdg-utils)")
                log.write_line(f"Opened {target}")
            except Exception as e:
                log.write_line(f"Could not open folder: {e}")
            return
 
        if event.button.id == "quit":
            self.action_request_quit()
            return

        if event.button.id == "pause":
            self.action_toggle_pause()
            return

        if event.button.id == "stop":
            self.action_stop_download()
            return

        if event.button.id == "skip":
            self.action_skip_item()
            return
        
        
        if event.button.id != "go":
            return

        url = self.query_one("#url", Input).value.strip()
        mode = self.query_one("#mode", Select).value
        subs = self.query_one("#subs", Checkbox).value
        chapters = self.query_one("#chapters", Checkbox).value
        thumbnail = self.query_one("#thumb", Checkbox).value
        audio_quality = self.query_one("#quality", Select).value
        log = self.query_one("#log", Log)
        button = self.query_one("#go", Button)

        if not url:
            log.write_line("Please paste a valid URL before downloading")
            return

        if not isinstance(mode, str):
            log.write_line("Please select a download format first.")
            return

        self._paint_bar(0.0, "--:--")
        button.disabled = True

        log.write_line("")
        log.write_line("Getting things ready...")
        try:
            os.makedirs(DOWNLOAD_DIR, exist_ok=True)
            if shutil.disk_usage(DOWNLOAD_DIR).free < 1_000_000_000:
                log.write_line("Less than 1GB space left")
        except OSError:
            pass
        log.write_line(f"URL: {url}")
        log.write_line(f"Selected format: {mode} | subs={subs} chapters={chapters} thumbnail={thumbnail}" + (f" quality={audio_quality}kbps" if mode == "audio" else ""))
        self._cancel_download.clear()

        _paused.clear()
        _skip.clear()
        self._is_playlist = False

        pause_button = self.query_one("#pause", Button)
        pause_button.label = "Pause"
        pause_button.disabled = False

        self.query_one("#stop", Button).disabled = False
        self.query_one("#skip", Button).disabled = True

        self._download_worker = self.run_worker(
            self.do_download(url, mode, subs, chapters, thumbnail, audio_quality),
            exclusive=True,
        )

    async def do_download(self, url: str, mode: str, subs: bool, chapters: bool, thumbnail: bool, audio_quality: str) -> None:
        log = self.query_one("#log", Log)

        def progress_hook(data):
            if data.get("status") == "downloading" and data.get("filename"):
                name = data["filename"]
                if name not in self._active_files:
                    self._active_files.append(name)
            if data.get("status") == "finished" and data.get("filename"):
                self._finished_files.append(data["filename"])
            self.call_from_thread(self.update_progress, data)

        self._last_logged = -10.0
        self._progress_files = {}
        self._finished_files = []
        self._active_files = []
        self._last_error = ""
        self._started_at = time.time()

        try:
            result = await self._resolve_and_download(
                url, mode, subs, chapters, thumbnail, audio_quality, progress_hook, log,
            )
        except _DownloadAborted:
            return
        except Exception as error:
            log.write_line(f"Something went wrong. Error: {error}")
            self.reset_interface(False)
            return

        self._report_outcome(result, log)

    @staticmethod
    def _cleanup_partials(active_files, keep=()) -> list:
        keep_set = {os.path.normcase(p) for p in keep if p}
        removed = []
        for name in dict.fromkeys(active_files):
            if not name or os.path.normcase(name) in keep_set:
                continue
            for candidate in (f"{name}.part", f"{name}.ytdl"):
                try:
                    if os.path.isfile(candidate):
                        os.remove(candidate)
                        removed.append(candidate)
                except OSError:
                    continue
        return removed

    async def _resolve_and_download(self, url, mode, subs, chapters, thumbnail, audio_quality, progress_hook, log):
        urls = parse_queue(url)

        if len(urls) > 1:
            log.write_line(f"Queue: {len(urls)} items")
            self._is_playlist = True
            self.query_one("#skip", Button).disabled = False
            return await asyncio.to_thread(
                download_queue, urls, mode, progress_hook, self._cancel_download,
                subs, chapters, thumbnail, audio_quality,
            )

        searching = not is_url(url)
        if searching:
            log.write_line(f"Searching for: {url}")
            entries = await asyncio.to_thread(search_entries, url, 5)
        else:
            entries = await asyncio.to_thread(get_playlist_entries, url)

        if self._cancel_download.is_set():
            log.write_line("Download stopped.")
            self.reset_interface(False)
            raise _DownloadAborted()

        if not entries:
            if searching:
                log.write_line("No results found.")
                self.reset_interface(False)
                raise _DownloadAborted()

            log.write_line("Not a playlist. Starting single download...")
            return await asyncio.to_thread(
                download, url, mode, progress_hook, self._cancel_download,
                subs, chapters, thumbnail, audio_quality,
            )

        title = f"Found {len(entries)} result(s)" if searching else None
        indices = await self.push_screen_wait(PlaylistModal(entries, title))

        if indices == "invalid":
            log.write_line("No valid video numbers selected")
            self.reset_interface(False)
            raise _DownloadAborted()

        if not indices:
            self.reset_interface(False)
            raise _DownloadAborted()

        self._is_playlist = True
        self.query_one("#skip", Button).disabled = len(indices) <= 1

        return await asyncio.to_thread(
            download_selection, url, mode, progress_hook, indices, entries,
            self._cancel_download, subs, chapters, thumbnail, audio_quality,
        )

    def _report_outcome(self, result, log) -> None:
        elapsed = time.time() - self._started_at

        if self._cancel_download.is_set():
            log.write_line("Download stopped.")
            for path in self._cleanup_partials(self._active_files, keep=self._finished_files):
                log.write_line(f"Removed partial file: {path}")
            log.write_line(f"Stopped after {elapsed:.0f}s")
            self.reset_interface(False)
            return

        if result == 0:
            log.write_line("The Download was completed successfully")
            for path in self._final_paths(dict.fromkeys(self._finished_files)):
                log.write_line(f"Saved: {path}")
            log.write_line(f"Finished in {elapsed:.0f}s")
            self.notify("Download complete", severity="information")
            self.reset_interface(True)
            return

        detail = f" Error: {self._last_error}" if self._last_error else ""
        log.write_line(f"Download failed.{detail}")
        hint = self._hint_for_error(self._last_error)
        if hint:
            log.write_line(hint)
        log.write_line(f"Failed after {elapsed:.0f}s")
        self.notify("Download failed", severity="error")
        self.reset_interface(False)

    def update_progress(self, data: dict) -> None:

        if data.get("status") == "downloading":
            key = data.get("filename") or "main"
            total = (
                data.get("total_bytes")
                or data.get("total_bytes_estimate")
                or 0
            )
            downloaded = data.get("downloaded_bytes", 0)

            if total:
                self._progress_files[key] = (downloaded, total)
                overall_done = sum(d for d, _ in self._progress_files.values())
                overall_total = sum(t for _, t in self._progress_files.values())
                percentage = overall_done / overall_total * 100 if overall_total else None
                done_text = f"{self._human_bytes(overall_done)}/{self._human_bytes(overall_total)}"

            else:
                try:
                    raw = self._clean(data.get("_percent_str", "0%")).replace("~", "").strip().strip("%")
                    percentage = float(raw)
                except ValueError:
                    percentage = None
                
                downloaded_str = self._clean(data.get("_downloaded_bytes_str", ""))
                done_text = f"{downloaded_str}/?" if downloaded_str else ""

            speed = self._clean(data.get("_speed_str"))
            if speed in ("", "Unknown B/s", "N/A", "Unknown"):
                speed = ""

            if percentage is not None:
                if percentage > 100:
                    percentage = 100
                self._paint_bar(percentage, self._clean(data.get("_eta_str", "")), speed, done_text)

                if percentage - self._last_logged >= 5.0:
                    self._last_logged = percentage
                    percent = self._clean(data.get("_percent_str", ""))
                    eta = self._clean(data.get("_eta_str", ""))

                    self.query_one("#log", Log).write_line(
                        f"Downloading: {percent} | Time Left: {eta} | Speed: {speed or '--'} | Size: {done_text or '--'}"
                    )

        elif data.get("status") == "playlist_item":
            self._progress_files = {}
            self._last_logged = -10.0
            self._paint_bar(0.0, "--:--")
            self.query_one("#log", Log).write_line(
                f"Video {data.get('number')}/{data.get('total')}: {data.get('title')}"
            )

        elif data.get("status") == "extractor":
            self.query_one("#log", Log).write_line(
                f"Using extractor: {data.get('extractor')}"
            )

        elif data.get("status") == "playlist_item_failed":
            self.query_one("#log", Log).write_line(
                f"Failed: {data.get('title')}"
            )

        elif data.get("status") == "playlist_item_skipped":
            self.query_one("#log", Log).write_line(f"Skipped: {data.get('title')}")

        elif data.get("status") == "playlist_summary":
            self.query_one("#log", Log).write_line(
                f"Summary: {data.get('succeeded')} succeeded, {data.get('failed')} failed, {data.get('skipped')} skipped."
            )

        elif data.get("status") == "finished":
            self.query_one("#log", Log).write_line(
                "Download complete. Processing the file..."
            )

        elif data.get("status") == "error":
            err = EveryDL._clean(str(data.get("error", "Unknown error")))
            if not err:
                err = "Unknown error"
            self._last_error = err
            self.query_one("#log", Log).write_line(f"Error: {err}")

    @staticmethod
    def _hint_for_error(err: str) -> str:
        low = (err or "").lower()
        if not low:
            return "Check URL or try again."
        if "ffmpeg" in low or "ffprobe" in low:
            return "Hint: ffmpeg missing/failed. If running from source, install ffmpeg and add to PATH. Exe already bundles it."
        if "no space" in low or "enospc" in low:
            return "Hint: no space left on disk. Free some up and retry."
        if "thumbnail" in low or "webp" in low or "convertthumbnail" in low:
            return "Hint: thumbnail embed failed. Retry with Embed thumbnail OFF."
        if "subtitle" in low:
            return "Hint: subtitle embed failed. Retry with Embed subtitles OFF (video may have no EN subs)."
        if "sign in" in low or "login" in low or "private" in low or "age" in low:
            return "Hint: video needs login/private. That needs cookies.txt (not added yet)."
        if "cancelled" in low or "cancel" in low:
            return ""
        return "Check URL or try again."

    def reset_interface(self, success: bool) -> None:

        if success:
            self._paint_bar(100.0, "--:--", self._last_speed, self._last_done)
        else:
            self._progress_files = {}
            self._paint_bar(0.0, "--:--")
        self.query_one("#go", Button).disabled = False

        pause_button = self.query_one("#pause", Button)
        pause_button.disabled = True
        pause_button.label = "Pause"

        self.query_one("#stop", Button).disabled = True
        self.query_one("#skip", Button).disabled = True

        _paused.clear()
        _skip.clear()
        self._cancel_download.clear()
        self._is_playlist = False


    def on_resize(self, event: events.Resize) -> None:
        width = max(20, min(EveryDL.BAR_WIDTH, int(event.size.width * 0.8) - 50))
        self.query_one("#bar", Static).update(self._render_bar(self._last_pct, width))
        self.query_one("#pct", Static).update(self._render_pct(self._last_pct, self._last_eta, self._last_speed, self._last_done))

    BINDINGS = [
        ("q", "request_quit", "Quit"),
        ("ctrl+v", "paste_clipboard", "Paste"),
        ("ctrl+p", "toggle_pause", "Pause/Resume"),
        Binding("ctrl+x", "stop_download", "Stop", priority=True),
        ("ctrl+n", "skip_item", "Skip"),
    ]
    ENABLE_COMMAND_PALETTE = False

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        if action == "stop_download":
            return not self.query_one("#stop", Button).disabled
        return True

    _cancel_download = threading.Event()
    _download_worker = None

    def action_request_quit(self):
        self._cancel_download.set()

        if self._download_worker:
            self._download_worker.cancel()

        self.exit()


def main():
    EveryDL().run()
    # yt-dlp runs in a non-daemon worker thread. Textual's exit() stops
    # the UI loop but that thread can keep the process alive, leaving the
    # console window open. Force-terminate once the UI is gone.
    os._exit(0)

if __name__ == "__main__":
    main()