"""Nina Kinect perception service."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
from threading import Condition, Thread
import time
import os
import json
from urllib.parse import urlsplit

AUTHORIZED_HOSTS = {
    ip.strip()
    for ip in os.getenv("NINA_AUTHORIZED_HOSTS", "").split(",")
    if ip.strip()
}
ROOT = Path(__file__).resolve().parent
changed = Condition()
latest = None
latest_snapshot = None


def capture():
    global latest, latest_snapshot
    with subprocess.Popen([ROOT / "stream"], stdout=subprocess.PIPE) as process:
        while line := process.stdout.readline(16):
            length = int(line)
            size = abs(length)
            if not 0 < size < 1_000_000:
                raise ValueError("Invalid JPEG frame length")
            jpeg = process.stdout.read(size)
            if len(jpeg) != size:
                break
            with changed:
                frame = time.monotonic(), jpeg
                if length < 0:
                    latest_snapshot = frame
                else:
                    latest = frame
                    changed.notify_all()
        raise RuntimeError("Kinect capture exited")


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        local = self.client_address[0] == "127.0.0.1"
        authorized = local or self.client_address[0] in AUTHORIZED_HOSTS
        path = urlsplit(self.path).path

        if authorized and path == "/health":
            with changed:
                frame = latest
            age = time.monotonic() - frame[0] if frame else None
            healthy = age is not None and age <= 2
            body = json.dumps({
                "healthy": healthy,
                "frame_age_seconds": round(age, 3) if age is not None else None
            }).encode()
            self.send_response(200 if healthy else 503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if authorized and path == "/snapshot.jpg":
            with changed:
                frame = latest_snapshot or latest
            if frame is None or time.monotonic() - frame[0] > 2:
                self.send_error(503)
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(frame[1])))
            self.end_headers()
            self.wfile.write(frame[1])
            return
        if not local or path != "/detect.mjpeg":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        previous = None
        try:
            while True:
                with changed:
                    if not changed.wait_for(lambda: latest is not None and latest is not previous, 4):
                        return
                    previous = latest
                _, jpeg = previous
                header = f"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: {len(jpeg)}\r\n\r\n"
                self.wfile.write(header.encode() + jpeg + b"\r\n")
        except OSError:
            return


if __name__ == "__main__":
    with ThreadingHTTPServer(("", 8768), Handler) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        capture()
