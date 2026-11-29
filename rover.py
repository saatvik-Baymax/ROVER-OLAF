#!/usr/bin/env python3
"""
Rover: live video, manual driving and "follow the red card" mode,
controlled from a web dashboard (index.html in the same folder).

Run on the Pi:   python3 rover.py
Open:            http://<pi-address>:8000   (Rover Wi-Fi: http://10.42.0.1:8000)
"""
import io
import json
import os
import threading
import time
import atexit

import numpy as np
import cv2
from flask import Flask, Response, request, jsonify, send_file
from gpiozero import Motor, OutputDevice
from picamera2 import Picamera2
from picamera2.encoders import MJPEGEncoder
from picamera2.outputs import FileOutput
from libcamera import Transform

try:                                   # gamepad support (sudo apt install python3-evdev)
    import evdev
    from evdev import ecodes as E
except ImportError:
    evdev = None

# ======================= settings =======================
PWMA, AIN1, AIN2 = 12, 23, 24    # TB6612 channel A (AO1/AO2)
PWMB, BIN1, BIN2 = 13, 5, 6      # TB6612 channel B (BO1/BO2)
STBY = 25

# Which side is on which channel, and which way round.
# Set from your test with the old drive.py (Left key = reverse, Right = forward, Up = turn left, Down = turn right):
# that means the LEFT wheels are on channel B and run backwards, the RIGHT wheels are on channel A and are fine.
LEFT_ON_CHANNEL = "B"   # "A" or "B"
LEFT_INVERT = False     # flip if the left wheels run the wrong way
RIGHT_INVERT = True     # flip if the right wheels run the wrong way
FLIP_IMAGE = True       # your camera is mounted upside down

WIDTH, HEIGHT, FPS = 640, 480, 30     # video sent to the dashboard
VW, VH = 480, 360                     # small frame used for target detection
PORT = 8000
MANUAL_WATCHDOG_S = 0.5               # manual: stop if no key/button command for this long
LINK_TIMEOUT_S = 1.5                  # follow: stop if the dashboard disappears for this long

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(HERE, "settings.json")

DEFAULTS = {
    "hue": 0,          # target colour (OpenCV hue 0-179; red is 0)
    "hue_width": 10,   # +/- around the hue
    "s_min": 90,       # minimum saturation (how colourful); wood/skin stay below this
    "v_min": 60,       # minimum brightness
    "stop_size": 0.45, # stop when the card is this tall in the picture (0-1)
    "speed": 0.60,     # follow forward speed
    "turn": 0.70,      # turn-in-place power (4WD needs a lot)
    "search": False,   # spin slowly to look for the card when it is lost
}


def load_settings():
    s = dict(DEFAULTS)
    try:
        with open(SETTINGS_FILE) as f:
            s.update({k: v for k, v in json.load(f).items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return s


def save_settings(s):
    try:
        with open(SETTINGS_FILE, "w") as f:
            json.dump(s, f, indent=2)
    except OSError:
        pass


# ======================= motors =======================
class Drive:
    def __init__(self):
        self._hold = [OutputDevice(p, initial_value=True) for p in (PWMA, PWMB, STBY)]
        chan_a = Motor(forward=AIN1, backward=AIN2, pwm=True)
        chan_b = Motor(forward=BIN1, backward=BIN2, pwm=True)
        if LEFT_ON_CHANNEL.upper() == "B":
            self.left, self.right = chan_b, chan_a
        else:
            self.left, self.right = chan_a, chan_b
        self.lock = threading.Lock()
        self.l = self.r = 0.0

    @staticmethod
    def _apply(motor, v):
        if v > 0:
            motor.forward(v)
        elif v < 0:
            motor.backward(-v)
        else:
            motor.stop()

    def set(self, l, r):
        l = max(-1.0, min(1.0, float(l)))
        r = max(-1.0, min(1.0, float(r)))
        with self.lock:
            self.l, self.r = l, r
            self._apply(self.left, -l if LEFT_INVERT else l)
            self._apply(self.right, -r if RIGHT_INVERT else r)

    def stop(self):
        self.set(0, 0)


# ======================= target detection =======================
HUE_SHIFT = ((np.arange(256) + 90) % 180).astype(np.uint8)   # moves red away from the 0/180 wrap


def find_target(bgr, s):
    """Find the biggest blob of the target colour. Returns (box or None, mask)."""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    h = cv2.LUT(hsv[:, :, 0], HUE_SHIFT).astype(np.int16)
    c = (s["hue"] + 90) % 180
    mask = ((np.abs(h - c) <= s["hue_width"])
            & (hsv[:, :, 1] >= s["s_min"])
            & (hsv[:, :, 2] >= s["v_min"])).astype(np.uint8) * 255
    mask = cv2.medianBlur(mask, 3)                                            # remove speckles
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))  # join border + dots into one card
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    H, W = mask.shape
    best = None
    for cnt in contours:
        x, y, w, hh = cv2.boundingRect(cnt)
        area = w * hh
        if area < 0.002 * W * H:                 # too small: noise
            continue
        if not (0.4 < w / hh < 2.5):              # the card is roughly square
            continue
        if best is None or area > best[4]:
            best = (x, y, w, hh, area)
    if best is None:
        return None, mask
    x, y, w, hh, _ = best
    return {"x": x / W, "y": y / H, "w": w / W, "h": hh / H}, mask


def learn_colour(bgr):
    """Learn the card's exact red (for the current lighting) from the middle of the picture.
    Only reddish pixels count, so the background can't be learned by mistake. Returns None if no red is there."""
    H, W = bgr.shape[:2]
    patch = cv2.cvtColor(bgr[int(H * .3):int(H * .7), int(W * .3):int(W * .7)], cv2.COLOR_BGR2HSV)
    px = patch.reshape(-1, 3)
    px = px[(px[:, 1] > 100) & (px[:, 2] > 50)]     # strongly coloured only (wood/skin are paler)
    hs = HUE_SHIFT[px[:, 0]].astype(np.int16)
    reddish = np.abs(hs - 90) <= 15            # close to pure red (pink-red to orange-red)
    px, hs = px[reddish], hs[reddish]
    if len(px) < 120:
        return None
    hue = int((np.median(hs) - 90) % 180)
    spread = int(np.percentile(np.abs(hs - np.median(hs)), 90))
    return {
        "hue": hue,
        "hue_width": int(max(6, min(14, spread + 3))),
        "s_min": int(max(90, min(200, np.median(px[:, 1]) * 0.6))),
        "v_min": int(max(40, min(200, np.median(px[:, 2]) * 0.40))),
    }


# ======================= rover brain =======================
class Rover:
    def __init__(self, drive, cam):
        self.drive, self.cam = drive, cam
        self.s = load_settings()
        self.mode = "manual"            # "manual" or "follow"
        self.note = "Ready"
        self.target = None
        self.arrived = False
        self.fps = 0.0
        self.last_manual = 0.0
        self.last_link = time.monotonic()
        self.last_seen_side = 1
        self.lost_since = None
        self.frame = None               # latest small BGR frame
        self.mask_jpg = None
        self.gamepad = None             # set by Gamepad when a pad is connected
        self.lock = threading.Lock()
        threading.Thread(target=self._vision_loop, daemon=True).start()
        threading.Thread(target=self._watchdog, daemon=True).start()

    # ---- commands from the dashboard
    def manual(self, l, r):
        self.mode = "manual"
        self.last_manual = time.monotonic()
        self.drive.set(l, r)

    def stop(self, why="Stopped"):
        self.mode = "manual"
        self.drive.stop()
        self.note = why

    def set_follow(self, on):
        if on:
            self.mode = "follow"
            self.arrived = False
            self.lost_since = None
            self.note = "Following"
        else:
            self.stop("Follow off")

    def learn(self):
        with self.lock:
            f = None if self.frame is None else self.frame.copy()
        if f is None:
            return None
        new = learn_colour(f)
        if new:
            self.s.update(new)
            save_settings(self.s)
        return new

    def update_settings(self, args):
        for k, default in DEFAULTS.items():
            if k in args:
                v = args[k]
                if isinstance(default, bool):
                    self.s[k] = str(v).lower() in ("1", "true", "on", "yes")
                elif isinstance(default, int):
                    self.s[k] = int(float(v))
                else:
                    self.s[k] = float(v)
        self.s["stop_size"] = min(0.95, max(0.1, self.s["stop_size"]))
        self.s["speed"] = min(1.0, max(0.3, self.s["speed"]))
        self.s["turn"] = min(1.0, max(0.3, self.s["turn"]))
        save_settings(self.s)

    def status(self):
        self.last_link = time.monotonic()
        return {
            "mode": self.mode, "note": self.note,
            "l": round(self.drive.l, 2), "r": round(self.drive.r, 2),
            "target": self.target, "arrived": self.arrived,
            "fps": round(self.fps, 1), "settings": self.s,
            "gamepad": self.gamepad.name if self.gamepad else None,
        }

    # ---- background loops
    def _watchdog(self):
        while True:
            time.sleep(0.1)
            now = time.monotonic()
            if self.mode == "manual" and (self.drive.l or self.drive.r) \
                    and now - self.last_manual > MANUAL_WATCHDOG_S:
                self.drive.stop()
            if self.mode == "follow" and now - self.last_link > LINK_TIMEOUT_S:
                self.stop("Link lost - stopped")

    def _vision_loop(self):
        t_prev = time.monotonic()
        n = 0
        smooth = None
        while True:
            try:
                yuv = self.cam.capture_array("lores")
                bgr = cv2.cvtColor(yuv, cv2.COLOR_YUV2BGR_I420)   # picamera2 YUV420 = I420 (Y, U, V planes)
            except Exception as e:                       # camera hiccup: keep going
                self.note = f"Camera error: {e}"
                time.sleep(0.2)
                continue
            box, mask = find_target(bgr, self.s)
            if box:
                cx, size = box["x"] + box["w"] / 2, max(box["w"], box["h"])
                if smooth is None:
                    smooth = [cx, size]
                else:
                    smooth = [0.6 * smooth[0] + 0.4 * cx, 0.6 * smooth[1] + 0.4 * size]
                box.update(cx=round(smooth[0], 3), size=round(smooth[1], 3), err=round(smooth[0] - 0.5, 3))
            else:
                smooth = None
            with self.lock:
                self.frame = bgr
                self.target = box
            if n % 5 == 0:
                ok, jpg = cv2.imencode(".jpg", mask, [cv2.IMWRITE_JPEG_QUALITY, 60])
                if ok:
                    self.mask_jpg = jpg.tobytes()
            if self.mode == "follow":
                self._follow_step(box)
            n += 1
            now = time.monotonic()
            if now - t_prev >= 1.0:
                self.fps = n / (now - t_prev)
                n, t_prev = 0, now

    def _follow_step(self, box):
        s = self.s
        if box is None:
            if self.lost_since is None:
                self.lost_since = time.monotonic()
            lost = time.monotonic() - self.lost_since
            if s["search"] and lost > 0.7:
                spin = max(0.45, s["turn"] * 0.75) * self.last_seen_side
                self.drive.set(spin, -spin)
                self.note = "Searching for target"
            else:
                self.drive.stop()
                self.note = "Target lost - waiting"
            return
        self.lost_since = None
        err, size = box["err"], box["size"]
        self.last_seen_side = 1 if err > 0 else -1
        stop_at = s["stop_size"]
        if self.arrived:
            if size < stop_at * 0.8:          # card moved away: go again
                self.arrived = False
            else:
                self.drive.stop()
                self.note = "Arrived at target"
                return
        if size >= stop_at:
            self.arrived = True
            self.drive.stop()
            self.note = "Arrived at target"
            return
        if abs(err) > 0.22:                    # far off to one side: turn in place
            t = max(0.45, s["turn"] * 0.8) * (1 if err > 0 else -1)
            self.drive.set(t, -t)
            self.note = "Turning to target"
            return
        closeness = size / stop_at              # 0 far .. 1 at the stop point
        fwd = s["speed"] * (1.0 if closeness < 0.6 else 0.7)
        fwd = max(0.4, fwd)
        steer = 1.6 * err
        self.drive.set(fwd * (1 + steer), fwd * (1 - steer))
        self.note = "Approaching target"


# ======================= gamepad =======================
class Gamepad:
    """USB / 2.4 GHz dongle gamepad (e.g. Redgear). Works without the dashboard.

    Left stick or D-pad : drive        START : follow on/off     B : stop
    LB / RB             : speed -/+    Y     : learn colour (card in the middle)
    Every button press is printed, so other pads can be re-mapped below.
    """
    DEADZONE = 0.18
    FOLLOW = {"BTN_START", "BTN_BASE4"}
    STOP = {"BTN_EAST", "BTN_B", "BTN_SELECT", "BTN_BASE3", "BTN_THUMB"}
    SLOWER = {"BTN_TL", "BTN_TOP2"}
    FASTER = {"BTN_TR", "BTN_PINKIE"}
    LEARN = {"BTN_WEST", "BTN_Y", "BTN_NORTH", "BTN_X", "BTN_TOP"}

    def __init__(self, rover):
        self.rover = rover
        self.name = None
        self.info = {}
        self.axes = {}
        self.dpad = [0, 0]
        self.moving = False
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._driver, daemon=True).start()

    @staticmethod
    def _is_pad(dev):
        caps = dev.capabilities()
        keys = caps.get(E.EV_KEY, [])
        axes = [c[0] if isinstance(c, tuple) else c for c in caps.get(E.EV_ABS, [])]
        buttons = any(k in keys for k in (E.BTN_SOUTH, E.BTN_TRIGGER, E.BTN_THUMB, E.BTN_START))
        return buttons and E.ABS_X in axes and E.ABS_Y in axes

    def _find(self):
        for path in evdev.list_devices():
            try:
                dev = evdev.InputDevice(path)
            except OSError:
                continue
            if self._is_pad(dev):
                return dev
            dev.close()
        return None

    def _reader(self):
        while True:
            dev = self._find()
            if dev is None:
                time.sleep(2)
                continue
            self.info = dict(dev.capabilities().get(E.EV_ABS, []))
            self.name = dev.name
            self.rover.gamepad = self
            print(f"Gamepad connected: {dev.name} ({dev.path})")
            try:
                for ev in dev.read_loop():
                    if ev.type == E.EV_ABS:
                        self._axis(ev.code, ev.value)
                    elif ev.type == E.EV_KEY and ev.value == 1:
                        self._button(ev.code)
            except OSError:
                pass
            print("Gamepad disconnected")
            self.name = None
            self.rover.gamepad = None
            self.axes.clear()
            self.dpad = [0, 0]
            if self.moving:
                self.rover.manual(0, 0)
                self.moving = False
            time.sleep(1)

    def _axis(self, code, value):
        if code in (E.ABS_HAT0X, E.ABS_HAT0Y):
            self.dpad[0 if code == E.ABS_HAT0X else 1] = max(-1, min(1, value))
            return
        ai = self.info.get(code)
        if ai is None:
            return
        mid, half = (ai.min + ai.max) / 2, max(1, (ai.max - ai.min) / 2)
        v = max(-1.0, min(1.0, (value - mid) / half))
        self.axes[code] = 0.0 if abs(v) < self.DEADZONE else v

    def _button(self, code):
        names = E.BTN.get(code) or E.KEY.get(code) or str(code)
        names = set(names) if isinstance(names, (list, tuple)) else {names}
        print("Gamepad button:", "/".join(sorted(names)))
        r = self.rover
        if names & self.STOP:
            self.moving = False
            r.stop("Stopped (gamepad)")
        elif names & self.FOLLOW:
            r.set_follow(r.mode != "follow")
        elif names & self.FASTER or names & self.SLOWER:
            step = 0.1 if names & self.FASTER else -0.1
            r.s["speed"] = round(min(1.0, max(0.3, r.s["speed"] + step)), 2)
            save_settings(r.s)
            r.note = f"Speed {int(r.s['speed'] * 100)}%"
        elif names & self.LEARN:
            r.note = "Colour learned" if r.learn() else "Learn failed: hold the card in the middle"
        else:
            r.note = "Gamepad: " + "/".join(sorted(names))

    @staticmethod
    def _lift(v):                       # BO motors stall below ~30% power
        return 0.0 if v == 0 else (max(0.3, abs(v)) if v > 0 else -max(0.3, abs(v)))

    def _driver(self):
        while True:
            time.sleep(0.05)
            if not self.name:
                continue
            r = self.rover
            r.last_link = time.monotonic()          # a connected pad counts as a live link in follow mode
            x, y = self.axes.get(E.ABS_X, 0.0), self.axes.get(E.ABS_Y, 0.0)
            if self.dpad != [0, 0]:
                x, y = float(self.dpad[0]), float(self.dpad[1])
            t, s = -y, x                            # stick up = forward, right = turn right
            if t == 0 and s == 0:
                if self.moving:
                    r.manual(0, 0)
                    self.moving = False
                continue
            sp, tp = r.s["speed"], r.s["turn"]
            if abs(t) < 0.25:                       # mostly sideways: spin in place
                l, rr = s * tp, -s * tp
            else:
                l, rr = t + 0.6 * s, t - 0.6 * s
                m = max(1.0, abs(l), abs(rr))
                l, rr = l / m * sp, rr / m * sp
            r.manual(self._lift(l), self._lift(rr))
            self.moving = True


# ======================= camera =======================
class StreamOutput(io.BufferedIOBase):
    def __init__(self):
        self.frame = None
        self.cond = threading.Condition()

    def write(self, buf):
        with self.cond:
            self.frame = bytes(buf)
            self.cond.notify_all()
        return len(buf)


def start_camera(output):
    cam = Picamera2()
    cfg = cam.create_video_configuration(
        main={"size": (WIDTH, HEIGHT)},
        lores={"size": (VW, VH), "format": "YUV420"},
        transform=Transform(hflip=FLIP_IMAGE, vflip=FLIP_IMAGE),
        controls={"FrameRate": FPS},
    )
    cam.configure(cfg)
    cam.start_recording(MJPEGEncoder(), FileOutput(output))
    return cam


# ======================= web server =======================
def make_app(rover, output):
    app = Flask(__name__)

    @app.after_request
    def cors(resp):
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/")
    def index():
        return send_file(os.path.join(HERE, "index.html"))

    @app.route("/stream.mjpg")
    def stream():
        def frames():
            while True:
                with output.cond:
                    output.cond.wait(timeout=2)
                    frame = output.frame
                if frame is None:
                    continue
                yield (b"--FRAME\r\nContent-Type: image/jpeg\r\nContent-Length: "
                       + str(len(frame)).encode() + b"\r\n\r\n" + frame + b"\r\n")
        return Response(frames(), mimetype="multipart/x-mixed-replace; boundary=FRAME")

    @app.route("/mask.jpg")
    def mask():
        if rover.mask_jpg is None:
            return "", 204
        return Response(rover.mask_jpg, mimetype="image/jpeg")

    @app.route("/drive")
    def drive():
        try:
            rover.manual(float(request.args.get("l", 0)), float(request.args.get("r", 0)))
        except ValueError:
            return jsonify(error="bad numbers"), 400
        return jsonify(ok=True)

    @app.route("/stop")
    def stop():
        rover.stop()
        return jsonify(ok=True)

    @app.route("/follow")
    def follow():
        rover.set_follow(request.args.get("on", "1") in ("1", "true", "on"))
        return jsonify(mode=rover.mode)

    @app.route("/learn")
    def learn():
        new = rover.learn()
        if not new:
            return jsonify(ok=False, error="Hold the card in the middle of the picture, closer"), 200
        return jsonify(ok=True, colour=new)

    @app.route("/settings")
    def settings():
        try:
            rover.update_settings(request.args)
        except ValueError:
            return jsonify(error="bad value"), 400
        return jsonify(rover.s)

    @app.route("/status")
    def status():
        return jsonify(rover.status())

    return app


def main():
    drive = Drive()
    atexit.register(drive.stop)
    output = StreamOutput()
    cam = start_camera(output)
    atexit.register(cam.stop_recording)
    rover = Rover(drive, cam)
    if evdev:
        Gamepad(rover)
    else:
        print("Gamepad support off: run  sudo apt install -y python3-evdev")
    print(f"Rover ready on port {PORT}  (Rover Wi-Fi: http://10.42.0.1:{PORT})  Ctrl+C to quit")
    make_app(rover, output).run(host="0.0.0.0", port=PORT, threaded=True)


if __name__ == "__main__":
    main()
