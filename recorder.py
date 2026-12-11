import argparse
import csv
import ipaddress
import json
import math
import re
import shutil
import threading
import time
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from game_input import VERTICAL_TESTS, GameInput, calibration_ready
from motion import MOTION_COLUMNS, TESTS, MotionDetector
from wrist import WRIST_LABELS

ROOT = Path(__file__).resolve().parent
CSV_COLUMNS = [
    "sample_index", "timestamp_unix_s", "packet_number",
    *(f"emg_{channel}_uv" for channel in range(1, 9)),
    *(f"accel_{axis}_g" for axis in "xyz"),
    *(f"gyro_{axis}_dps" for axis in "xyz"),
    *MOTION_COLUMNS,
]


class MindRoveSource:
    def __init__(self, address, port):
        try:
            from mindrove.board_shim import BoardIds, BoardShim, MindRoveInputParams
        except ImportError as exc:
            raise RuntimeError("Install the MindRove SDK with the setup commands in README.md.") from exc
        board_id = BoardIds.MINDROVE_WIFI_BOARD.value
        params = MindRoveInputParams()
        params.ip_address = address
        params.ip_port = port
        self.board = BoardShim(board_id, params)
        emg = BoardShim.get_emg_channels(board_id)
        accel = BoardShim.get_accel_channels(board_id)
        gyro = BoardShim.get_gyro_channels(board_id)
        if (len(emg), len(accel), len(gyro)) != (8, 3, 3):
            raise RuntimeError("The SDK did not report the expected Armband 2 channel layout.")
        self.rate = BoardShim.get_sampling_rate(board_id)
        self.channels = [
            BoardShim.get_timestamp_channel(board_id),
            BoardShim.get_package_num_channel(board_id),
            *emg, *accel, *gyro,
        ]
        try:
            self.board.prepare_session()
            self.board.start_stream()
        except Exception:
            self.close()
            raise

    def read(self):
        return self.board.get_board_data()[self.channels].T.tolist()

    def close(self):
        if self.board.is_prepared():
            self.board.release_session()


class DemoSource:
    rate = 500

    def __init__(self):
        self.started = time.monotonic()
        self.wall_start = time.time()
        self.next_index = 0
        self.elevation = 0.0

    def read(self, detector, game=None):
        end = int((time.monotonic() - self.started) * self.rate)
        if game:
            detector = game.vertical
        calibration = detector.calibration
        rows = []
        for index in range(self.next_index, end):
            t = index / self.rate
            elapsed = t % 2.8
            task = None
            if calibration:
                elapsed = calibration.elapsed(detector.tick) - calibration.READY_SECONDS
                elapsed += (index - self.next_index) / self.rate
                task = calibration.task
            elif detector.is_wrist:
                task = WRIST_LABELS[int(t / 2.8) % len(WRIST_LABELS)]
            else:
                task = detector.directions[int(t / 2.8) % 2]

            amplitude = 7
            linear = 0
            vertical_accel = 0
            acceleration = None
            gyro = (0, 0, 0)
            if task == "activate" and elapsed > .25:
                amplitude = 105
            elif detector.is_wrist:
                active = task in ("flexion", "extension") and .22 <= elapsed < 2.35
                if active:
                    amplitude = 115
            elif task in detector.directions:
                sign = 1 if task == detector.directions[0] else -1
                if detector.test == "anterior_dorsal":
                    amplitude, linear = self.motion(elapsed, sign)
                elif detector.is_elevation:
                    if detector.gate_enabled and .22 <= elapsed < 1.20:
                        amplitude = 105
                elif detector.is_vertical:
                    if detector.gate_enabled and .22 <= elapsed < 1.10:
                        amplitude = 105
                    vertical_accel = self.vertical_motion(elapsed, sign)
                else:
                    if detector.gate_enabled and .22 <= elapsed < .95:
                        amplitude = 100
                    if .42 <= elapsed < .78:
                        angular_rate = sign * 65
                        gyro = (0, angular_rate, 0) if detector.test == "tilt" else (angular_rate, 0, 0)
            if detector.is_elevation:
                moving = task in ("up", "down") and .38 <= elapsed < .78
                if moving:
                    rate = 60 if task == "up" else -60
                elif elapsed < 0 or (calibration is None and elapsed >= 1.5):
                    rate = max(-60, min(60, -self.elevation * self.rate))
                else:
                    rate = 0
                self.elevation += rate / self.rate
                angle = math.radians(self.elevation)
                gyro = (0, rate, 0)
                acceleration = (-math.sin(angle), 0, math.cos(angle))
            emg = []
            for ch in range(8):
                strength = amplitude
                if detector.is_wrist and task in ("flexion", "extension") and amplitude > 7:
                    group = ch < 4 if task == "flexion" else ch >= 4
                    strength = amplitude if group else 13
                emg.append(
                    strength * (.7 * math.sin(2 * math.pi * (35 + 7 * ch) * t)
                                + .3 * math.sin(2 * math.pi * (71 + 9 * ch) * t))
                )
            if acceleration is None:
                acceleration = (linear, 0, 1 + vertical_accel)
            rows.append([self.wall_start + t, index % 256, *emg, *acceleration, *gyro])
        self.next_index = end
        return rows

    @staticmethod
    def vertical_motion(elapsed, sign):
        if .42 <= elapsed < .62:
            return sign * .27
        if .80 <= elapsed < 1.00:
            return -sign * .27
        return 0

    @staticmethod
    def motion(elapsed, sign):
        if .42 <= elapsed < .59:
            return 100, sign * .33
        if .59 <= elapsed < .72:
            return 100, -sign * .24
        return (100 if .25 <= elapsed < .8 else 7), 0

    def close(self):
        pass


class Recorder:
    def __init__(self, folder):
        self.folder = folder.resolve()
        self.folder.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.shutdown = threading.Event()
        self.thread = None
        self.stop_stream = None
        self.source = None
        self.mode = None
        self.state = "offline"
        self.error = ""
        self.rate = None
        self.preview = deque()
        self.capture = None
        self.detector = None
        self.detectors = {}
        self.game = None
        self.test = "anterior_dorsal"
        self.gate_settings = {
            test: (test == "anterior_dorsal", 100) for test in TESTS
        }

    def connect(self, mode, address, port):
        with self.lock:
            if self.shutdown.is_set() or (self.thread and self.thread.is_alive()):
                raise ValueError("Wait for the current connection to close.")
            self.mode = mode
            self.state = "connecting"
            self.error = ""
            self.rate = None
            self.preview.clear()
            self.stop_stream = threading.Event()
            self.thread = threading.Thread(target=self.stream, args=(mode, address, port))
            self.thread.start()

    def stream(self, mode, address, port):
        source = None
        try:
            source = DemoSource() if mode == "demo" else MindRoveSource(address, port)
            with self.lock:
                self.source = source
                self.rate = source.rate
                self.preview = deque(maxlen=source.rate)
                self.detector = self.detector_for(self.test)
            receiving_by = time.monotonic() + 5
            while not self.stop_stream.wait(.025):
                with self.lock:
                    if self.ingest():
                        self.state = "online"
                        receiving_by = time.monotonic() + 5
                    elif time.monotonic() > receiving_by:
                        raise RuntimeError("No samples received for 5 seconds. Check the band and its Wi-Fi connection.")
        except Exception as exc:
            with self.lock:
                if not self.stop_stream.is_set():
                    self.error = str(exc)
        finally:
            with self.lock:
                try:
                    self.finish_capture()
                except OSError as exc:
                    self.error = f"Could not finalize the recording: {exc}"
                self.source = None
                self.detector = None
                self.detectors.clear()
                self.game = None
            try:
                if source is not None:
                    source.close()
            except Exception as exc:
                with self.lock:
                    self.error = f"Could not release the device: {exc}"
            finally:
                with self.lock:
                    self.state = "offline"
                    self.preview.clear()

    def ingest(self):
        if self.mode == "demo":
            rows = self.source.read(self.detector, self.game)
        else:
            rows = self.source.read()
        if not rows:
            return False
        self.preview.extend(row[2:10] for row in rows)
        estimates = []
        game = self.game
        now = time.monotonic()
        if game and now - game.last_sample >= .5:
            self.game = game = None
        for row in rows:
            estimates.append(self.detector.feed(row))
            if game:
                if game.vertical is not self.detector:
                    game.vertical.feed(row)
                game.update(row, now)
        if self.capture:
            capture = self.capture
            capture["writer"].writerows(
                (index, *row, *estimate)
                for index, (row, estimate) in enumerate(zip(rows, estimates), capture["count"])
            )
            capture["count"] += len(rows)
            capture["file"].flush()
        return True

    def select_test(self, test):
        if test not in TESTS:
            raise ValueError("Select a valid motion test.")
        with self.lock:
            if self.capture or (self.detector and self.detector.calibration):
                raise ValueError("Finish or cancel the current session before changing tests.")
            if self.state in ("connecting", "disconnecting"):
                raise ValueError("Wait for the connection to settle before changing tests.")
            if test != self.test:
                if self.detector:
                    self.detector = self.detector_for(test)
                self.test = test

    def detector_for(self, test):
        if test not in self.detectors:
            self.detectors[test] = MotionDetector(self.rate, test, *self.gate_settings[test])
        return self.detectors[test]

    def game_status(self):
        with self.lock:
            available = {test: calibration_ready(self.detectors.get(test)) for test in VERTICAL_TESTS}
            state = self.game.status() if self.game else {"ready": False, "y": 0}
            return {
                **state, "available": available, "online": self.state == "online",
                "vertical": self.game.vertical.test if self.game else None,
            }

    def game_neutral(self, vertical):
        if vertical not in VERTICAL_TESTS:
            raise ValueError("Choose valid game controls.")
        with self.lock:
            if self.state != "online":
                raise ValueError("Connect a signal source before clearing the game direction.")
            if self.detector.calibration:
                raise ValueError("Finish calibration before clearing the game direction.")
            self.ingest()
            if not calibration_ready(self.detectors.get(vertical)):
                raise ValueError("Calibrate the selected game controls and any enabled EMG gates first.")
            self.game = GameInput(self.detectors[vertical])

    def game_stop(self):
        with self.lock:
            self.game = None

    def configure_gate(self, enabled, percent):
        if type(enabled) is not bool or type(percent) is not int or not 1 <= percent <= 300:
            raise ValueError("Enter a whole-number EMG threshold from 1% to 300%.")
        with self.lock:
            if self.detector and self.detector.calibration:
                raise ValueError("Finish or cancel calibration before changing the EMG gate.")
            if self.gate_settings[self.test] == (enabled, percent):
                return
            if self.detector:
                if self.capture and self.source:
                    self.ingest()
                self.detector.configure_gate(enabled, percent)
            self.gate_settings[self.test] = (enabled, percent)

    def calibrate(self, cancel=False, emg_only=False):
        with self.lock:
            if self.state != "online" or not self.detector:
                raise ValueError("Connect to a signal source first.")
            if self.capture and not cancel:
                raise ValueError("Stop the recording before calibrating.")
            self.ingest()
            if cancel:
                self.detector.cancel()
            else:
                self.detector.calibrate(emg_only)
                self.game = None

    def start(self, name):
        with self.lock:
            if self.state != "online" or not self.source:
                raise ValueError("Connect to a signal source first.")
            if self.capture:
                raise ValueError("A recording is already running.")
            if self.detector.calibration:
                raise ValueError("Finish or cancel calibration before recording.")
            self.ingest()
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            label = re.sub(r"[^A-Za-z0-9_-]+", "-", name.strip())[:48].strip("-_") or "session"
            source = "demo" if self.mode == "demo" else "mindrove"
            path = self.folder / f"{stamp}_{source}_{label}_{uuid4().hex[:8]}.csv"
            output = path.open("x", newline="", encoding="utf-8")
            try:
                writer = csv.writer(output)
                writer.writerow(CSV_COLUMNS)
                output.flush()
            except OSError:
                output.close()
                raise
            self.capture = dict(path=path, file=output, writer=writer, count=0, started=time.monotonic())

    def finish_capture(self):
        if self.capture:
            capture = self.capture
            self.capture = None
            capture["file"].close()

    def stop(self):
        with self.lock:
            if self.capture:
                try:
                    if self.source:
                        self.ingest()
                finally:
                    self.finish_capture()

    def disconnect(self):
        with self.lock:
            if self.thread and self.thread.is_alive():
                try:
                    if self.capture and self.source:
                        self.ingest()
                finally:
                    self.state = "disconnecting"
                    self.stop_stream.set()

    def close(self):
        self.shutdown.set()
        try:
            self.disconnect()
        finally:
            if self.thread:
                self.thread.join()

    def status(self):
        with self.lock:
            capture = self.capture
            gate_enabled, threshold_percent = self.gate_settings[self.test]
            return {
                "state": self.state, "mode": self.mode, "error": self.error, "test": self.test,
                "rate": self.rate, "preview": list(self.preview),
                "gate_enabled": gate_enabled, "threshold_percent": threshold_percent,
                "motion": self.detector.status() if self.detector else None,
                "recording": capture["path"].name if capture else None,
                "samples": capture["count"] if capture else 0,
                "seconds": time.monotonic() - capture["started"] if capture else 0,
            }

    def files(self):
        with self.lock:
            active = self.capture["path"] if self.capture else None
            files = []
            for path in sorted(self.folder.glob("*.csv"), reverse=True):
                if path == active or not path.is_file() or path.is_symlink():
                    continue
                stat = path.stat()
                files.append({"name": path.name, "modified": stat.st_mtime, "bytes": stat.st_size})
            return files


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def log_message(self, fmt, *args):
        if self.path not in ("/api/status", "/api/game/input"):
            super().log_message(fmt, *args)

    def respond(self, content, media, status=200):
        self.send_response(status)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(content)

    def json(self, payload, status=200):
        self.respond(json.dumps(payload, allow_nan=False).encode(), "application/json", status)

    def allowed_host(self):
        port = self.server.server_port
        if self.headers.get("Host") in (f"localhost:{port}", f"127.0.0.1:{port}"):
            return True
        self.json({"error": "Open the recorder using its local URL."}, 403)
        return False

    def do_GET(self):
        if not self.allowed_host():
            return
        path = urlsplit(self.path).path
        app = self.server.recorder
        if path == "/api/status":
            status = app.status()
            status["preview"] = [
                [v if math.isfinite(v) else None for v in row] for row in status["preview"]
            ]
            self.json(status)
        elif path == "/api/game/input":
            self.json(app.game_status())
        elif path == "/api/files":
            self.json(app.files())
        elif path.startswith("/recordings/"):
            from urllib.parse import unquote
            name = unquote(path.removeprefix("/recordings/"))
            self.download(app, name)
        elif path in ("/", "/app.js", "/games.js", "/style.css"):
            filename, media = {
                "/": ("index.html", "text/html; charset=utf-8"),
                "/app.js": ("app.js", "text/javascript; charset=utf-8"),
                "/games.js": ("games.js", "text/javascript; charset=utf-8"),
                "/style.css": ("style.css", "text/css; charset=utf-8"),
            }[path]
            self.respond((ROOT / "web" / filename).read_bytes(), media)
        else:
            self.json({"error": "Page not found."}, 404)

    def download(self, app, name):
        if not re.fullmatch(r"[A-Za-z0-9_-]+\.csv", name):
            self.json({"error": "Recording not found."}, 404)
            return
        with app.lock:
            path = app.folder / name
            if (app.capture and path == app.capture["path"]) or path.is_symlink() or not path.is_file():
                self.json({"error": "Recording not found or still in progress."}, 404)
                return
            source = path.open("rb")
            size = path.stat().st_size
        with source:
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            shutil.copyfileobj(source, self.wfile)

    def do_POST(self):
        if not self.allowed_host():
            return
        if self.headers.get("X-Recorder-Request") != "1" or self.headers.get("Origin") not in (
            None, f"http://{self.headers.get('Host')}"
        ):
            self.json({"error": "Use the local recorder page to send commands."}, 403)
            return
        app = self.server.recorder
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                raise ValueError("Invalid request length.")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("Invalid request.")
            if self.path == "/api/connect":
                mode = data.get("mode")
                if mode not in ("device", "demo"):
                    raise ValueError("Select a source.")
                address = "192.168.4.1"
                port = 4210
                if mode == "device":
                    address = str(ipaddress.IPv4Address(data.get("address", address)))
                    port = int(data.get("port", port))
                    if not 1 <= port <= 65535:
                        raise ValueError("Enter a device port from 1 to 65535.")
                app.connect(mode, address, port)
            elif self.path == "/api/disconnect":
                app.disconnect()
            elif self.path == "/api/test":
                app.select_test(data.get("test"))
            elif self.path == "/api/game/neutral":
                app.game_neutral(data.get("vertical"))
            elif self.path == "/api/game/stop":
                app.game_stop()
            elif self.path == "/api/gate":
                app.configure_gate(data.get("enabled"), data.get("percent"))
            elif self.path == "/api/calibrate/emg":
                app.calibrate(emg_only=True)
            elif self.path == "/api/calibrate":
                app.calibrate()
            elif self.path == "/api/calibrate/cancel":
                app.calibrate(cancel=True)
            elif self.path == "/api/start":
                if not isinstance(data.get("name", ""), str):
                    raise ValueError("Enter a session name.")
                app.start(data.get("name", ""))
            elif self.path == "/api/stop":
                app.stop()
            else:
                self.json({"error": "Page not found."}, 404)
                return
        except (ValueError, TypeError) as exc:
            self.json({"error": str(exc)}, 400)
            return
        except Exception as exc:
            self.json({"error": str(exc)}, 500)
            return
        self.json({"ok": True})


def main():
    parser = argparse.ArgumentParser(description="Local MindRove Armband 2 recorder")
    parser.add_argument("--port", type=int, default=8765, help="local website port")
    parser.add_argument("--output", type=Path, default=ROOT / "recordings", help="directory for CSVs")
    args = parser.parse_args()
    recorder = Recorder(args.output)
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.recorder = recorder
        print(f"Open http://127.0.0.1:{server.server_port}/ in your browser.", flush=True)
        print(f"Recordings directory: {recorder.folder}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            recorder.close()


if __name__ == "__main__":
    main()
