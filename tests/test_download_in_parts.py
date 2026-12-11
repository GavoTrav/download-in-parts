"""End-to-end test against a local, throttled HTTP server that supports Range requests.

Covers: link parsing and de-duplication, pause, resume, restart, and
auto-extracting a multi-volume 7z archive (skipped if 7-Zip is not installed).

Run:  python tests/test_download_in_parts.py
"""
import hashlib
import http.server
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from tkinter import messagebox

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import download_in_parts as dip  # noqa: E402

WORK = tempfile.mkdtemp(prefix="dip-test-")
SRV = os.path.join(WORK, "srv")
OUT = os.path.join(WORK, "out")
os.makedirs(SRV)
dip.STATE_FILE = os.path.join(WORK, "state.json")


class RangeHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        path = os.path.join(SRV, self.path.lstrip("/"))
        if not os.path.isfile(path):
            self.send_response(404)
            self.end_headers()
            return
        size, start = os.path.getsize(path), 0
        rng = self.headers.get("Range")
        if rng:
            start = int(rng.split("=")[1].split("-")[0])
            if start >= size:
                self.send_response(416)
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{size - 1}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(size - start))
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            while True:
                b = f.read(64 * 1024)
                if not b:
                    break
                try:
                    self.wfile.write(b)
                except OSError:
                    return
                time.sleep(0.03)


def main():
    seven = dip.find_7z()
    payload = os.urandom(6_000_000)
    src = os.path.join(WORK, "payload.bin")
    with open(src, "wb") as f:
        f.write(payload)
    if seven:
        subprocess.run([seven, "a", "-mx0", "-v2m", os.path.join(SRV, "payload.7z"), src],
                       check=True, capture_output=True)
    else:
        for i in range(3):
            with open(os.path.join(SRV, f"payload.bin.{i + 1:03d}"), "wb") as f:
                f.write(payload[i * 2_000_000:(i + 1) * 2_000_000])
    parts = sorted(os.listdir(SRV))

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    root = dip.tk.Tk()
    root.withdraw()
    app = dip.App(root)
    app.v_folder.set(OUT)
    app.v_clip.set(False)
    messagebox.askyesno = lambda *a, **k: True

    def pump(seconds, until=None):
        end = time.time() + seconds
        while time.time() < end:
            root.update()
            time.sleep(0.05)
            if until and until():
                return True
        return False

    text = ("Some links:\n" + "\n".join(f"<http://127.0.0.1:{port}/{p}>," for p in parts)
            + f"\nduplicate: http://127.0.0.1:{port}/{parts[0]}")
    added, found = app.add_links(text)
    assert (added, found) == (len(parts), len(parts) + 1), (added, found)

    pump(0.8)
    app.pause_all()
    pump(1.0)
    assert all(i.status == "Paused" for i in app.items), [i.status for i in app.items]
    partial = [i for i in app.items if i.done]
    assert partial, "nothing downloaded before pause"
    for i in partial:
        assert os.path.getsize(i.path + ".partial") == i.done
        assert i.done < 2_100_000
    print("pause ok")

    app.tree.selection_set(str(app.items[0].id))
    app.restart_selected()
    app.pause_all()
    pump(0.3)
    assert app.items[0].done == 0 and not os.path.exists(app.items[0].path + ".partial")
    print("restart ok")

    app.start_all()
    if seven:
        def finished():
            return (not app.extracting and app.items[0].status in ("Extracted", "Extract failed")
                    and all(i.status in ("Done", "Extracted") for i in app.items[1:]))
    else:
        def finished():
            return all(i.status == "Done" for i in app.items)
    assert pump(60, finished), [(i.name, i.status, i.error) for i in app.items]
    print("resume ok")

    if seven:
        assert app.items[0].status == "Extracted", app.items[0].error
        with open(os.path.join(OUT, "payload", "payload.bin"), "rb") as f:
            got = f.read()
        print("extract ok")
    else:
        got = b"".join(open(i.path, "rb").read() for i in app.items)
        print("7-Zip not found, extract test skipped")
    assert hashlib.sha256(got).digest() == hashlib.sha256(payload).digest()

    app.save()
    assert os.path.exists(dip.STATE_FILE)
    srv.shutdown()
    root.destroy()
    shutil.rmtree(WORK, ignore_errors=True)
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    main()
