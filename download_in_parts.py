"""Download in Parts - a small, portable download manager.

Paste text containing links and they are downloaded in parallel, with
pause/resume, retries, clipboard watching, joining of split files and
automatic extraction of multi-part archives through 7-Zip.

The queue and settings are kept in download-in-parts.json next to the program.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

APP = "Download in Parts"
VERSION = "1.0.0"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
CHUNK = 256 * 1024
RETRIES = 8
URL_RE = re.compile(r"""https?://[^\s<>"'`]+""", re.I)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ACTIVE = ("Downloading", "Connecting")
FINISHED = ("Done", "Extracted")


def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def resource(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


STATE_FILE = os.path.join(app_dir(), "download-in-parts.json")


def human(n):
    if n is None:
        return "?"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def safe_name(n):
    n = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", n).strip(" .")
    return n[:200]


def name_from_url(url):
    return safe_name(os.path.basename(urllib.parse.unquote(urllib.parse.urlparse(url).path)))


def is_first_part(name):
    n = name.lower()
    if re.search(r"\.part0*1\.rar$", n):
        return True
    if re.search(r"\.part\d+\.rar$", n):
        return False
    if re.search(r"\.(7z|zip|rar)\.0*1$", n):
        return True
    return bool(re.search(r"\.(7z|zip|rar)$", n))


def archive_base(name):
    n = re.sub(r"\.part\d+\.rar$", "", name, flags=re.I)
    n = re.sub(r"\.(7z|zip|rar)(\.\d+)?$", "", n, flags=re.I)
    return n or "extracted"


def find_7z():
    for cand in ("7z.exe", "7za.exe", "7zr.exe"):
        p = os.path.join(app_dir(), cand)
        if os.path.exists(p):
            return p
    for cand in ("7z", "7za"):
        p = shutil.which(cand)
        if p:
            return p
    for base in (os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", "")):
        p = os.path.join(base, "7-Zip", "7z.exe")
        if base and os.path.exists(p):
            return p
    return None


class Item:
    FIELDS = ("id", "url", "name", "folder", "status", "size", "done", "error")

    def __init__(self, id, url, name, folder):
        self.id, self.url, self.name, self.folder = id, url, name, folder
        self.status, self.size, self.done, self.error = "Queued", None, 0, ""
        self.speed = 0.0

    @property
    def path(self):
        return os.path.join(self.folder, self.name)

    def to_dict(self):
        return {f: getattr(self, f) for f in self.FIELDS}

    @classmethod
    def from_dict(cls, d):
        it = cls(d["id"], d["url"], d["name"], d["folder"])
        for f in cls.FIELDS:
            if f in d:
                setattr(it, f, d[f])
        if it.status == "Extracting":
            it.status = "Done"
        elif it.status in ACTIVE or it.status.startswith("Retry"):
            it.status = "Queued"
        return it


class Downloader(threading.Thread):
    def __init__(self, app, item):
        super().__init__(daemon=True)
        self.app, self.item, self.stop = app, item, threading.Event()

    def run(self):
        it = self.item
        try:
            self._run()
        except Exception as e:
            it.status, it.error = "Failed", str(e)
        it.speed = 0
        self.app.dirty = True

    def _run(self):
        it = self.item
        os.makedirs(it.folder, exist_ok=True)
        if os.path.exists(it.path):
            it.size = it.done = os.path.getsize(it.path)
            it.status = "Done"
            return
        err = ""
        for attempt in range(1, RETRIES + 1):
            if self.stop.is_set():
                it.status = "Paused"
                return
            tmp = it.path + ".partial"
            have = os.path.getsize(tmp) if os.path.exists(tmp) else 0
            headers = {"User-Agent": UA, "Accept": "*/*"}
            if have:
                headers["Range"] = f"bytes={have}-"
            it.status = "Connecting"
            try:
                req = urllib.request.Request(it.url, headers=headers)
                with urllib.request.urlopen(req, timeout=30) as r:
                    if have and r.status == 200:
                        have = 0  # server does not support resuming
                    if not have:
                        self._maybe_rename(r.headers.get("Content-Disposition", ""))
                        tmp = it.path + ".partial"
                    length = r.headers.get("Content-Length")
                    it.size = have + int(length) if length else None
                    it.done, it.status, it.error = have, "Downloading", ""
                    t0, b0 = time.time(), have
                    with open(tmp, "ab" if have else "wb") as f:
                        while True:
                            if self.stop.is_set():
                                it.status = "Paused"
                                return
                            buf = r.read(CHUNK)
                            if not buf:
                                break
                            f.write(buf)
                            it.done += len(buf)
                            now = time.time()
                            if now - t0 >= 1:
                                it.speed = (it.done - b0) / (now - t0)
                                t0, b0 = now, it.done
                if it.size is not None and it.done != it.size:
                    raise IOError(f"incomplete ({human(it.done)} of {human(it.size)})")
                os.replace(tmp, it.path)
                it.size = it.done
                it.status = "Done"
                return
            except urllib.error.HTTPError as e:
                if e.code == 416 and have:
                    os.replace(tmp, it.path)
                    it.size = it.done = have
                    it.status = "Done"
                    return
                err = f"HTTP {e.code} {e.reason}"
                if e.code in (400, 401, 403, 404, 410, 451):
                    it.status, it.error = "Failed", err
                    return
            except Exception as e:
                err = str(getattr(e, "reason", e))
            it.error, it.speed = err, 0
            it.status = f"Retry {attempt}/{RETRIES}"
            if self.stop.wait(min(60, 2 ** attempt)):
                it.status = "Paused"
                return
        it.status, it.error = "Failed", err

    def _maybe_rename(self, cd):
        it = self.item
        if "." in it.name and not it.name.startswith("download"):
            return
        m = (re.search(r"filename\*=(?:UTF-8'')?([^;]+)", cd, re.I)
             or re.search(r'filename="?([^";]+)"?', cd, re.I))
        if m:
            new = safe_name(urllib.parse.unquote(m.group(1).strip().strip('"')))
            if new:
                it.name = self.app.unique_name(new, it.folder, exclude=it)


class App:
    COLS = (("name", "Name", 340), ("size", "Size", 80), ("progress", "Progress", 170),
            ("speed", "Speed", 85), ("status", "Status", 170))

    def __init__(self, root):
        self.root = root
        self.items, self.workers, self.rows = [], {}, {}
        self.lock = threading.Lock()
        self.next_id, self.running, self.dirty = 1, False, False
        self.last_save, self.last_clip = 0.0, None
        self.extracting = False
        self._flash, self._flash_until = "", 0.0
        s = self._load()
        self.v_folder = tk.StringVar(value=s.get("folder") or os.path.join(app_dir(), "Downloads"))
        self.v_parallel = tk.IntVar(value=s.get("parallel", 4))
        self.v_clip = tk.BooleanVar(value=s.get("watch_clipboard", False))
        self.v_extract = tk.BooleanVar(value=s.get("auto_extract", True))
        self.v_autostart = tk.BooleanVar(value=s.get("auto_start", True))
        self.v_password = tk.StringVar(value=s.get("password", ""))
        self.v_status = tk.StringVar()
        self._build()
        for it in self.items:
            self._insert_row(it)
        self.v_clip.trace_add("write", lambda *a: self._reset_clip())
        self._reset_clip()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.tick()

    # Persistence

    def _load(self):
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return {}
        self.items = [Item.from_dict(d) for d in data.get("items", [])]
        self.next_id = max([i.id for i in self.items], default=0) + 1
        return data.get("settings", {})

    def save(self):
        data = {
            "settings": {
                "folder": self.v_folder.get(), "parallel": self._parallel(),
                "watch_clipboard": self.v_clip.get(), "auto_extract": self.v_extract.get(),
                "auto_start": self.v_autostart.get(), "password": self.v_password.get(),
            },
            "items": [i.to_dict() for i in self.items],
        }
        tmp = STATE_FILE + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=1)
            os.replace(tmp, STATE_FILE)
        except OSError:
            pass
        self.dirty, self.last_save = False, time.time()

    # Window

    def _build(self):
        r = self.root
        r.title(f"{APP} {VERSION}")
        r.geometry("1100x640")
        r.minsize(760, 460)
        try:
            r.iconbitmap(resource("icon.ico"))
        except tk.TclError:
            pass
        style = ttk.Style()
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Treeview", rowheight=22)

        top = ttk.Frame(r, padding=(10, 10, 10, 4))
        top.pack(fill="x")
        ttk.Label(top, text="Paste links (any text works, links are picked out automatically):").pack(anchor="w")
        box = ttk.Frame(top)
        box.pack(fill="x", pady=(4, 0))
        self.txt = tk.Text(box, height=5, wrap="none", font=("Consolas", 9), undo=True)
        self.txt.pack(side="left", fill="x", expand=True)
        btns = ttk.Frame(box)
        btns.pack(side="left", fill="y", padx=(8, 0))
        ttk.Button(btns, text="Add links", command=self.add_from_box, width=16).pack(fill="x")
        ttk.Button(btns, text="Paste & add", command=self.add_from_clipboard, width=16).pack(fill="x", pady=4)
        ttk.Button(btns, text="Load .txt file...", command=self.add_from_file, width=16).pack(fill="x")
        self.txt.bind("<Control-Return>", lambda e: (self.add_from_box(), "break")[1])

        opts = ttk.Frame(r, padding=(10, 4))
        opts.pack(fill="x")
        ttk.Label(opts, text="Save to:").pack(side="left")
        ttk.Entry(opts, textvariable=self.v_folder).pack(side="left", fill="x", expand=True, padx=4)
        ttk.Button(opts, text="Browse...", command=self.pick_folder).pack(side="left")
        ttk.Label(opts, text="  At once:").pack(side="left")
        ttk.Spinbox(opts, from_=1, to=16, width=4, textvariable=self.v_parallel).pack(side="left", padx=4)

        opts2 = ttk.Frame(r, padding=(10, 0, 10, 4))
        opts2.pack(fill="x")
        ttk.Checkbutton(opts2, text="Start downloads when added", variable=self.v_autostart).pack(side="left")
        ttk.Checkbutton(opts2, text="Watch clipboard for links", variable=self.v_clip).pack(side="left", padx=12)
        ttk.Checkbutton(opts2, text="Auto-extract archives (7-Zip)", variable=self.v_extract).pack(side="left")
        ttk.Label(opts2, text="  Archive password:").pack(side="left")
        ttk.Entry(opts2, textvariable=self.v_password, width=16, show="•").pack(side="left", padx=4)

        bar = ttk.Frame(r, padding=(10, 4))
        bar.pack(fill="x")
        ttk.Label(bar, text="All:").pack(side="left", padx=(0, 4))
        for text, cmd in (("▶ Start", self.start_all), ("⏸ Pause", self.pause_all),
                          ("↻ Retry failed", self.retry_failed), ("Clear finished", self.clear_finished)):
            ttk.Button(bar, text=text, command=cmd).pack(side="left", padx=(0, 4))
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Label(bar, text="Selected:").pack(side="left", padx=(0, 4))
        for text, cmd in (("▶ Resume", self.start_selected), ("⏸ Pause", self.pause_selected),
                          ("⟲ Restart", self.restart_selected), ("✕ Remove", self.remove_selected),
                          ("Join...", self.join_selected)):
            ttk.Button(bar, text=text, command=cmd).pack(side="left", padx=(0, 4))
        ttk.Button(bar, text="Open folder", command=self.open_folder).pack(side="right")

        mid = ttk.Frame(r, padding=(10, 0, 10, 0))
        mid.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(mid, columns=[c[0] for c in self.COLS], show="headings", selectmode="extended")
        for key, title, width in self.COLS:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, stretch=(key == "name"),
                             anchor="w" if key in ("name", "status", "progress") else "e")
        sb = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        self.tree.tag_configure("Done", foreground="#1a7f37")
        self.tree.tag_configure("Extracted", foreground="#1a7f37")
        self.tree.tag_configure("Failed", foreground="#cf222e")
        self.tree.tag_configure("Extract failed", foreground="#cf222e")
        self.tree.tag_configure("Paused", foreground="#888888")

        self.menu = tk.Menu(r, tearoff=0)
        self.menu.add_command(label="Start / resume", command=self.start_selected)
        self.menu.add_command(label="Pause", command=self.pause_selected)
        self.menu.add_command(label="Restart from scratch", command=self.restart_selected)
        self.menu.add_separator()
        self.menu.add_command(label="Move to top", command=lambda: self.move_selected(top=True))
        self.menu.add_command(label="Move to bottom", command=lambda: self.move_selected(top=False))
        self.menu.add_separator()
        self.menu.add_command(label="Copy link(s)", command=self.copy_selected)
        self.menu.add_command(label="Show error", command=self.show_error)
        self.menu.add_command(label="Open folder", command=self.open_folder)
        self.menu.add_separator()
        self.menu.add_command(label="Remove from list", command=self.remove_selected)
        self.tree.bind("<Button-3>", self._popup)
        self.tree.bind("<Delete>", lambda e: self.remove_selected())
        self.tree.bind("<Control-a>", lambda e: self.tree.selection_set(self.tree.get_children()))
        self.tree.bind("<Control-v>", lambda e: self.add_from_clipboard())
        self.tree.bind("<Double-1>", lambda e: self.open_folder())

        ttk.Label(r, textvariable=self.v_status, padding=(10, 4), anchor="w").pack(fill="x")

    def _popup(self, e):
        row = self.tree.identify_row(e.y)
        if row and row not in self.tree.selection():
            self.tree.selection_set(row)
        if self.tree.selection():
            self.menu.tk_popup(e.x_root, e.y_root)

    def _values(self, it):
        if it.status in FINISHED:
            prog = "■" * 10 + "  100%"
        elif it.size:
            pct = min(100, it.done * 100 // it.size)
            prog = "■" * (pct // 10) + "□" * (10 - pct // 10) + f"  {pct}%"
        elif it.done:
            prog = human(it.done)
        else:
            prog = ""
        speed = f"{human(it.speed)}/s" if it.status == "Downloading" and it.speed else ""
        status = it.status
        if it.error and (it.status in ("Failed", "Extract failed") or it.status.startswith("Retry")):
            status = f"{it.status}: {it.error}"
        return (it.name, human(it.size) if it.size else "", prog, speed, status)

    def _insert_row(self, it):
        iid = str(it.id)
        vals = self._values(it)
        self.tree.insert("", "end", iid=iid, values=vals, tags=(it.status,))
        self.rows[iid] = vals

    def _parallel(self):
        try:
            return max(1, min(16, int(self.v_parallel.get())))
        except (tk.TclError, ValueError):
            return 4

    # Adding links

    def unique_name(self, name, folder, exclude=None):
        with self.lock:
            taken = {i.name.lower() for i in self.items if i is not exclude and i.folder == folder}
            base, ext = os.path.splitext(name)
            if base.lower().endswith(".tar"):
                base, ext2 = os.path.splitext(base)
                ext = ext2 + ext
            cand, n = name, 2
            while (cand.lower() in taken or os.path.exists(os.path.join(folder, cand))
                   or os.path.exists(os.path.join(folder, cand + ".partial"))):
                cand, n = f"{base} ({n}){ext}", n + 1
            return cand

    def add_links(self, text):
        found = [u.rstrip(").,;]>}'\"") for u in URL_RE.findall(text or "")]
        known = {i.url for i in self.items}
        folder = self.v_folder.get().strip() or os.path.join(app_dir(), "Downloads")
        added = 0
        for u in found:
            if u in known:
                continue
            known.add(u)
            it = Item(self.next_id, u, "", folder)
            it.name = self.unique_name(name_from_url(u) or f"download{self.next_id}", folder)
            self.next_id += 1
            with self.lock:
                self.items.append(it)
            self._insert_row(it)
            added += 1
        if added and self.v_autostart.get():
            self.running = True
        self.dirty = True
        return added, len(found)

    def _report_add(self, added, found):
        if found == 0:
            self.flash("No links found in that text.")
        else:
            skipped = found - added
            self.flash(f"Added {added} link(s)" + (f", skipped {skipped} duplicate(s)" if skipped else "") + ".")

    def add_from_box(self):
        added, found = self.add_links(self.txt.get("1.0", "end"))
        if added:
            self.txt.delete("1.0", "end")
        self._report_add(added, found)

    def add_from_clipboard(self):
        try:
            clip = self.root.clipboard_get()
        except tk.TclError:
            clip = ""
        self.last_clip = clip
        self._report_add(*self.add_links(clip))

    def add_from_file(self):
        p = filedialog.askopenfilename(filetypes=[("Text files", "*.txt"), ("All files", "*.*")])
        if p:
            with open(p, encoding="utf-8-sig", errors="replace") as f:
                self._report_add(*self.add_links(f.read()))

    def pick_folder(self):
        p = filedialog.askdirectory(initialdir=self.v_folder.get() or app_dir())
        if p:
            self.v_folder.set(os.path.normpath(p))
            self.dirty = True

    def _reset_clip(self):
        try:
            self.last_clip = self.root.clipboard_get()
        except tk.TclError:
            self.last_clip = ""

    # Actions

    def selected(self):
        ids = set(self.tree.selection())
        return [i for i in self.items if str(i.id) in ids]

    def start_all(self):
        for it in self.items:
            if it.status in ("Paused", "Failed"):
                it.status, it.error = "Queued", ""
        self.running = True
        self.dirty = True

    def pause_all(self):
        self.running = False
        for w in self.workers.values():
            w.stop.set()
        for it in self.items:
            if it.status == "Queued":
                it.status = "Paused"
        self.dirty = True

    def retry_failed(self):
        for it in self.items:
            if it.status == "Failed":
                it.status, it.error = "Queued", ""
            elif it.status == "Extract failed":
                it.status, it.error = "Done", ""
        self.running = True
        self.dirty = True

    def start_selected(self):
        for it in self.selected():
            if it.status in ("Paused", "Failed", "Queued"):
                it.status, it.error = "Queued", ""
        self.running = True

    def pause_selected(self):
        for it in self.selected():
            w = self.workers.get(it.id)
            if w:
                w.stop.set()
            elif it.status == "Queued" or it.status.startswith("Retry"):
                it.status = "Paused"

    def restart_selected(self):
        sel = self.selected()
        if not sel or not messagebox.askyesno(APP, f"Delete the downloaded data for {len(sel)} item(s) and start over?"):
            return
        for it in sel:
            self._stop_and_wait(it)
            for p in (it.path, it.path + ".partial"):
                try:
                    os.remove(p)
                except OSError:
                    pass
            it.status, it.done, it.size, it.error = "Queued", 0, None, ""
        self.running = True

    def _stop_and_wait(self, it):
        w = self.workers.pop(it.id, None)
        if w:
            w.stop.set()
            w.join(timeout=3)

    def remove_selected(self):
        sel = self.selected()
        if not sel:
            return
        unfinished = [i for i in sel if i.status not in FINISHED]
        delete = False
        if unfinished:
            ans = messagebox.askyesnocancel(
                APP, f"Remove {len(sel)} item(s).\n\nAlso delete partial downloads of the "
                     f"{len(unfinished)} unfinished one(s)?\n(Finished files are never deleted.)")
            if ans is None:
                return
            delete = ans
        for it in sel:
            self._stop_and_wait(it)
            if delete and it in unfinished:
                try:
                    os.remove(it.path + ".partial")
                except OSError:
                    pass
            self._drop(it)
        self.dirty = True

    def clear_finished(self):
        for it in [i for i in self.items if i.status in FINISHED]:
            self._drop(it)
        self.dirty = True

    def _drop(self, it):
        with self.lock:
            self.items.remove(it)
        self.tree.delete(str(it.id))
        self.rows.pop(str(it.id), None)

    def move_selected(self, top):
        sel = self.selected()
        with self.lock:
            rest = [i for i in self.items if i not in sel]
            self.items = sel + rest if top else rest + sel
        for idx, it in enumerate(self.items):
            self.tree.move(str(it.id), "", idx)
        self.dirty = True

    def copy_selected(self):
        sel = self.selected()
        if sel:
            text = "\n".join(i.url for i in sel)
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.last_clip = text

    def show_error(self):
        sel = self.selected()
        if sel:
            msg = "\n\n".join(f"{i.name}\n{i.url}\n{i.status}: {i.error or 'no error'}" for i in sel[:10])
            messagebox.showinfo(APP, msg)

    def open_folder(self):
        sel = self.selected()
        folder = sel[0].folder if sel else self.v_folder.get()
        os.makedirs(folder, exist_ok=True)
        if sel and os.path.exists(sel[0].path):
            subprocess.Popen(["explorer", "/select,", sel[0].path])
        else:
            os.startfile(folder)

    def join_selected(self):
        sel = self.selected()
        if len(sel) < 2:
            messagebox.showinfo(APP, "Select two or more finished parts (in order) to join them into one file.\n\n"
                                     "For .rar / .7z parts you don't need this: use auto-extract instead.")
            return
        if any(i.status not in FINISHED for i in sel):
            messagebox.showwarning(APP, "All selected parts must be finished first.")
            return
        guess = re.sub(r"\.(\d{2,4}|part\d+)$", "", sel[0].name, flags=re.I)
        out = filedialog.asksaveasfilename(initialdir=sel[0].folder, initialfile=guess)
        if not out:
            return
        paths = [i.path for i in sel]
        self.flash(f"Joining {len(paths)} parts...")

        def work():
            try:
                with open(out, "wb") as o:
                    for p in paths:
                        with open(p, "rb") as f:
                            shutil.copyfileobj(f, o, 4 * 1024 * 1024)
                size = human(os.path.getsize(out))
                self.root.after(0, lambda: self.flash(f"Joined into {out} ({size})."))
            except Exception as e:
                msg = str(e)
                self.root.after(0, lambda: messagebox.showerror(APP, f"Join failed: {msg}"))
        threading.Thread(target=work, daemon=True).start()

    # Extraction

    def _auto_extract(self):
        if self.extracting or not self.v_extract.get():
            return
        if any(i.status not in ("Done", "Extracted", "Extract failed", "Failed") for i in self.items):
            return
        firsts = [i for i in self.items if i.status == "Done" and is_first_part(i.name)]
        if not firsts:
            return
        seven = find_7z()
        if not seven:
            for it in firsts:
                it.status, it.error = "Extract failed", "7-Zip not found (install it or put 7z.exe next to this program)"
            return
        self.extracting = True
        pw = self.v_password.get()

        def work():
            for it in firsts:
                it.status = "Extracting"
                dest = os.path.join(it.folder, archive_base(it.name))
                cmd = [seven, "x", it.path, "-o" + dest, "-y", "-bso0", "-bsp0", "-p" + pw if pw else "-p-"]
                try:
                    res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True,
                                         text=True, creationflags=NO_WINDOW)
                    if res.returncode == 0:
                        it.status, it.error = "Extracted", ""
                    else:
                        lines = (res.stderr or res.stdout or "").strip().splitlines()
                        it.status, it.error = "Extract failed", (lines[-1] if lines else f"7-Zip exit {res.returncode}")
                except Exception as e:
                    it.status, it.error = "Extract failed", str(e)
                self.dirty = True
            self.extracting = False
        threading.Thread(target=work, daemon=True).start()

    # Main loop

    def flash(self, msg):
        self._flash, self._flash_until = msg, time.time() + 4

    def tick(self):
        try:
            self._tick()
        finally:
            self.root.after(400, self.tick)

    def _tick(self):
        for iid in [k for k, w in self.workers.items() if not w.is_alive()]:
            del self.workers[iid]

        if self.running:
            free = self._parallel() - len(self.workers)
            for it in self.items:
                if free <= 0:
                    break
                if it.status == "Queued" and it.id not in self.workers:
                    w = Downloader(self, it)
                    self.workers[it.id] = w
                    it.status = "Connecting"
                    w.start()
                    free -= 1
            if not self.workers and not any(i.status == "Queued" for i in self.items):
                self.running = False

        self._auto_extract()

        if self.v_clip.get():
            try:
                clip = self.root.clipboard_get()
            except tk.TclError:
                clip = ""
            if clip != self.last_clip:
                self.last_clip = clip
                if URL_RE.search(clip):
                    added, _ = self.add_links(clip)
                    if added:
                        self.flash(f"Grabbed {added} link(s) from clipboard.")

        for it in self.items:
            iid = str(it.id)
            vals = self._values(it)
            if self.rows.get(iid) != vals:
                self.rows[iid] = vals
                tag = "Retry" if it.status.startswith("Retry") else it.status
                self.tree.item(iid, values=vals, tags=(tag,))
                if it.status in ("Done", "Failed", "Paused", "Extracted"):
                    self.dirty = True

        counts = {}
        for it in self.items:
            key = "Retrying" if it.status.startswith("Retry") else it.status
            counts[key] = counts.get(key, 0) + 1
        speed = sum(i.speed for i in self.items if i.status == "Downloading")
        line = " · ".join(f"{n} {k.lower()}" for k, n in counts.items()) or "Paste some links to get started."
        if speed:
            line += f"    |    {human(speed)}/s"
        if self._flash_until > time.time():
            line = self._flash + "    |    " + line
        self.v_status.set(line)

        if self.dirty and time.time() - self.last_save > 2:
            self.save()

    def on_close(self):
        active = [w for w in self.workers.values() if w.is_alive()]
        if active and not messagebox.askyesno(APP, f"{len(active)} download(s) in progress.\n"
                                                   "Quit anyway? (They will resume next time.)"):
            return
        for w in active:
            w.stop.set()
        for w in active:
            w.join(timeout=2)
        for it in self.items:
            if it.status in ACTIVE or it.status.startswith("Retry"):
                it.status = "Queued"
        self.save()
        self.root.destroy()


def main():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
