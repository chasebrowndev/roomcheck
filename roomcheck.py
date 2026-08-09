#!/usr/bin/env python3
"""Room cleanliness checker — webcam photo, Claude verdict, phone notification.

A timer runs `check` every hour. What that does depends on state:

    state clean, hour in CHECK_HOURS  → scheduled check
    state dirty, any hour             → nag check (re-judge, then decide)
    otherwise                         → no-op, exit 0

The hourly run always re-judges *before* notifying, which is what makes the loop
self-terminating: the only way to stop the nagging is to actually clean the room.
There is deliberately no snooze or mute.

Judging is a one-shot `claude -p`, so it runs on a Claude subscription with no
API key. A verdict that fails to parse, times out, or comes back "unclear" is
INCONCLUSIVE: no state change, no message. A flaky judge must never be able to
start a nag loop it cannot stop.

Everything tunable lives in the config file (see `config.example.env`); nothing
about one machine is baked into this script. Zero third-party deps — stdlib plus
ffmpeg/curl/claude subprocesses.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _xdg(var: str, default: str) -> Path:
    return Path(os.environ.get(var) or Path.home() / default)


CONFIG_DIR = _xdg("XDG_CONFIG_HOME", ".config") / "roomcheck"
STATE_DIR = _xdg("XDG_STATE_HOME", ".local/state") / "roomcheck"
CONFIG = Path(os.environ.get("ROOMCHECK_CONFIG") or CONFIG_DIR / "config.env")
STATE = STATE_DIR / "state.json"
PHOTOS = STATE_DIR / "photos"

CAPTURE_TIMEOUT = 60
JUDGE_TIMEOUT = 240


def log(msg: str) -> None:
    """Timestamped line to stderr — journald picks these up."""
    print(f"[{datetime.now():%H:%M:%S}] {msg}", file=sys.stderr, flush=True)


# ── Config ────────────────────────────────────────────────────────────────────

_DEFAULTS: dict[str, str] = {
    "BOT_TOKEN": "",
    "CHAT_ID": "",
    "DEVICE": "/dev/video0",
    "RESOLUTION": "1280x720",
    # Frames discarded before the keeper, so auto-exposure can settle. Too low
    # and the shot comes back blown out or near-black on most webcams.
    "WARMUP_FRAMES": "30",
    # 0 / 90 / 180 / 270. Use 180 for an upside-down mounted camera.
    "ROTATE": "0",
    # Several frames judged together: one frame is enough for a person crossing
    # the room, or a single odd angle, to flip the verdict on an unchanged room.
    "SHOTS": "3",
    "SHOT_GAP": "2.0",
    "MIN_CONFIDENCE": "0.6",
    "CHECK_HOURS": "12,18",
    "RETAIN_DAYS": "14",
    "MODEL": "claude-sonnet-5",
    "CLAUDE_BIN": "",           # empty → resolve `claude` from PATH
    "CRITERIA_FILE": "",        # empty → config dir, then the shipped default
}

_cfg: dict[str, str] | None = None


def cfg(key: str) -> str:
    """One config value, falling back to the built-in default."""
    global _cfg
    if _cfg is None:
        loaded: dict[str, str] = {}
        try:
            for line in CONFIG.read_text().splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                loaded[k.strip()] = v.strip().strip("'\"")
            # A key present but blank means "use the default", not "empty".
            loaded = {k: v for k, v in loaded.items()
                      if v != "" or k in ("BOT_TOKEN", "CHAT_ID")}
        except OSError:
            pass
        _cfg = {**_DEFAULTS, **loaded}
    return _cfg.get(key, _DEFAULTS.get(key, ""))


def cfg_int(key: str) -> int:
    try:
        return int(float(cfg(key)))
    except ValueError:
        return int(float(_DEFAULTS[key]))


def cfg_float(key: str) -> float:
    try:
        return float(cfg(key))
    except ValueError:
        return float(_DEFAULTS[key])


def check_hours() -> tuple[int, ...]:
    out = []
    for part in cfg("CHECK_HOURS").split(","):
        part = part.strip()
        if part.isdigit() and 0 <= int(part) <= 23:
            out.append(int(part))
    return tuple(out) or (12, 18)


def criteria_path() -> Path:
    """Explicit override, else the user's copy, else the shipped default."""
    if cfg("CRITERIA_FILE"):
        return Path(cfg("CRITERIA_FILE")).expanduser()
    user = CONFIG_DIR / "criteria.md"
    return user if user.exists() else HERE / "criteria.example.md"


def claude_bin() -> str | None:
    explicit = cfg("CLAUDE_BIN")
    if explicit:
        return explicit if Path(explicit).exists() else shutil.which(explicit)
    return shutil.which("claude")


def configured() -> bool:
    return bool(cfg("BOT_TOKEN") and cfg("CHAT_ID"))


# ── State ─────────────────────────────────────────────────────────────────────

def load_state() -> dict:
    try:
        with open(STATE) as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get("status") in ("clean", "dirty"):
            return data
    except (OSError, ValueError):
        pass
    return {"status": "clean", "since": None, "last_run": None}


def save_state(state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, STATE)


def dirty_for(state: dict) -> str:
    """Human phrase for how long the room has been dirty."""
    since = state.get("since")
    if not since:
        return ""
    mins = int((time.time() - since) / 60)
    if mins < 90:
        return f"{max(mins, 1)} min"
    hrs = mins / 60
    if hrs < 48:
        return f"{hrs:.0f} hr"
    return f"{hrs / 24:.0f} days"


# ── Capture ───────────────────────────────────────────────────────────────────

def _filters() -> str:
    """Warm-up discard plus any rotation, as one ffmpeg filter chain."""
    vf = rf"select='gte(n\,{cfg_int('WARMUP_FRAMES')})'"
    rot = cfg_int("ROTATE") % 360
    if rot == 90:
        vf += ",transpose=1"
    elif rot == 180:
        vf += ",hflip,vflip"
    elif rot == 270:
        vf += ",transpose=2"
    return vf


def _grab(out: Path) -> bool:
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-f", "v4l2", "-input_format", "mjpeg",
        "-video_size", cfg("RESOLUTION"),
        "-i", cfg("DEVICE"),
        "-vf", _filters(),
        "-frames:v", "1", "-q:v", "3", "-y", str(out),
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=CAPTURE_TIMEOUT)
    except subprocess.TimeoutExpired:
        log("capture: ffmpeg timed out")
        return False
    except FileNotFoundError:
        log("capture: ffmpeg not installed")
        return False
    if r.returncode != 0 or not out.exists() or out.stat().st_size < 5000:
        log(f"capture failed (rc={r.returncode}): {r.stderr.strip()[:300]}")
        return False
    return True


def capture() -> list[Path]:
    """SHOTS frames spaced SHOT_GAP apart. Returns what it actually got —
    empty means the camera never cooperated, a short list is still usable."""
    PHOTOS.mkdir(parents=True, exist_ok=True)
    stamp = f"{datetime.now():%Y-%m-%d_%H%M%S}"
    shots: list[Path] = []
    n, gap = max(1, cfg_int("SHOTS")), cfg_float("SHOT_GAP")
    for i in range(n):
        if i:
            time.sleep(gap)
        out = PHOTOS / f"{stamp}_{i + 1}.jpg"
        if _grab(out):
            shots.append(out)
    if shots:
        kb = sum(p.stat().st_size for p in shots) // 1024
        log(f"captured {len(shots)}/{n} frames ({stamp}, {kb} KB)")
    return shots


def prune_photos() -> None:
    cutoff = time.time() - cfg_int("RETAIN_DAYS") * 86400
    for p in PHOTOS.glob("*.jpg"):
        try:
            if p.stat().st_mtime < cutoff:
                p.unlink()
        except OSError:
            pass


# ── Judge ─────────────────────────────────────────────────────────────────────

def _extract_json(text: str) -> dict | None:
    """Pull the JSON object out of a model reply, tolerating ``` fences."""
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(),
                  flags=re.MULTILINE).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        obj = json.loads(text[start:end + 1])
        return obj if isinstance(obj, dict) else None
    except ValueError:
        return None


def judge(photos: list[Path]) -> dict | None:
    """Ask Claude to rule on the photos as a set. None means inconclusive."""
    path = criteria_path()
    try:
        criteria = path.read_text()
    except OSError:
        log(f"judge: criteria file missing at {path}")
        return None
    binary = claude_bin()
    if not binary:
        log("judge: `claude` not found — set CLAUDE_BIN in the config")
        return None

    listing = "\n".join(f"  {p}" for p in photos)
    prompt = (
        f"{criteria}\n\n"
        f"Read all {len(photos)} of these images — same room, taken seconds apart:\n"
        f"{listing}\n\n"
        "Work through the violation list in order, count what you can clearly see "
        "across the set, then apply the threshold.\n\n"
        'Respond with ONLY this JSON object:\n'
        '{"verdict": "clean" | "dirty" | "unclear", "confidence": <0.0-1.0>, '
        '"issues": ["short phrase", ...], "note": "<one short sentence>"}'
    )
    cmd = [
        binary, "-p", prompt,
        "--model", cfg("MODEL"),
        "--allowedTools", "Read",
        "--add-dir", str(PHOTOS),
        "--output-format", "json",
        "--append-system-prompt",
        "You are a strict image judge. Reply with ONLY one JSON object, no prose, "
        "no code fences, no explanation.",
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=JUDGE_TIMEOUT, cwd=str(HERE))
    except subprocess.TimeoutExpired:
        log("judge: claude timed out")
        return None
    if r.returncode != 0:
        log(f"judge: claude exited {r.returncode}: {r.stderr.strip()[:300]}")
        return None

    envelope = _extract_json(r.stdout)
    if not envelope:
        log(f"judge: unparseable envelope: {r.stdout.strip()[:300]}")
        return None
    if envelope.get("is_error"):
        log(f"judge: claude reported error: {str(envelope.get('result'))[:200]}")
        return None

    verdict = _extract_json(str(envelope.get("result", "")))
    if not verdict or verdict.get("verdict") not in ("clean", "dirty", "unclear"):
        log(f"judge: bad verdict payload: {str(envelope.get('result'))[:300]}")
        return None
    if verdict["verdict"] == "unclear":
        log(f"judge: unclear — {verdict.get('note', '')}")
        return None

    try:
        conf = float(verdict.get("confidence", 0))
    except (TypeError, ValueError):
        conf = 0.0
    floor = cfg_float("MIN_CONFIDENCE")
    if conf < floor:
        log(f"judge: confidence {conf} below {floor} — discarding run")
        return None

    verdict["issues"] = [str(i) for i in (verdict.get("issues") or [])][:4]
    log(f"verdict={verdict['verdict']} conf={conf} issues={verdict['issues']}")
    return verdict


# ── Telegram (send-only) ──────────────────────────────────────────────────────

def _api(method: str, args: list[str]) -> bool:
    if not configured():
        log("telegram: BOT_TOKEN/CHAT_ID not configured — nothing sent")
        return False
    cmd = ["curl", "-sS", "-m", "45", "-F", f"chat_id={cfg('CHAT_ID')}", *args,
           f"https://api.telegram.org/bot{cfg('BOT_TOKEN')}/{method}"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        log("telegram: request timed out")
        return False
    except FileNotFoundError:
        log("telegram: curl not installed")
        return False
    ok = r.returncode == 0 and '"ok":true' in r.stdout
    if not ok:
        log(f"telegram {method} failed: {(r.stdout or r.stderr).strip()[:300]}")
    return ok


def send_photo(photo: Path, caption: str) -> bool:
    return _api("sendPhoto", ["-F", f"photo=@{photo}", "-F", f"caption={caption}"])


def send_message(text: str) -> bool:
    return _api("sendMessage", ["-F", f"text={text}"])


# ── The check ─────────────────────────────────────────────────────────────────

def run_check(force: bool = False, dry_run: bool = False) -> int:
    state = load_state()
    hour = datetime.now().hour
    is_nag = state["status"] == "dirty"

    if not (force or dry_run or is_nag or hour in check_hours()):
        return 0  # quiet hour, room is clean — nothing to do

    # With nowhere to deliver a verdict, running the machine would flip state to
    # dirty and then re-judge every hour into the void. Stay put until configured.
    if not dry_run and not configured():
        log(f"not configured ({CONFIG}) — skipping run")
        return 0

    log(f"{'nag' if is_nag else 'scheduled'} check "
        f"(state={state['status']}, hour={hour})")

    photos = capture()
    if not photos:
        return 1
    photo = photos[-1]   # the one attached to the notification
    prune_photos()

    verdict = judge(photos)
    if verdict is None:
        log("inconclusive — state unchanged, nothing sent")
        return 1

    if dry_run:
        print(json.dumps(verdict, indent=2))
        log("dry run — no message sent, no state change")
        return 0

    now = time.time()
    state["last_run"] = now

    if verdict["verdict"] == "dirty":
        bullets = "\n".join(f"• {i}" for i in verdict["issues"])
        if is_nag:
            caption = f"⏰ Still dirty — {dirty_for(state)} now.\n{bullets}"
        else:
            state["since"] = now
            state["status"] = "dirty"
            caption = f"🚨 Room's dirty.\n{bullets}"
        send_photo(photo, caption.strip())
    else:
        if is_nag:
            send_message(f"✅ Room's clean — took {dirty_for(state)}. Nagging off.")
        else:
            log("clean and already clean — staying quiet")
        state["status"] = "clean"
        state["since"] = None

    save_state(state)
    return 0


# ── Setup / status ────────────────────────────────────────────────────────────

def run_setup() -> int:
    """Resolve CHAT_ID by reading whatever you just sent the bot."""
    if not cfg("BOT_TOKEN"):
        print(f"Put your BotFather token in {CONFIG} first:\n\n"
              f"  BOT_TOKEN=123456:ABC-your-token\n  CHAT_ID=\n")
        return 1
    print("Send your bot any message in Telegram now, then press Enter...")
    input()
    r = subprocess.run(
        ["curl", "-sS", "-m", "30",
         f"https://api.telegram.org/bot{cfg('BOT_TOKEN')}/getUpdates"],
        capture_output=True, text=True)
    data = _extract_json(r.stdout) or {}
    chats = [str(u["message"]["chat"]["id"])
             for u in data.get("result", [])
             if isinstance(u, dict) and u.get("message", {}).get("chat", {}).get("id")]
    if not chats:
        print(f"No messages found. Raw response:\n{r.stdout[:500]}")
        return 1
    chat_id = chats[-1]
    text = CONFIG.read_text()
    text = (re.sub(r"^CHAT_ID=.*$", f"CHAT_ID={chat_id}", text, flags=re.MULTILINE)
            if re.search(r"^CHAT_ID=", text, flags=re.MULTILINE)
            else text.rstrip() + f"\nCHAT_ID={chat_id}\n")
    CONFIG.write_text(text)
    CONFIG.chmod(0o600)
    print(f"CHAT_ID={chat_id} saved to {CONFIG}")
    return 0


def run_status() -> int:
    state = load_state()
    last = state.get("last_run")
    hours = ", ".join(f"{h}:00" for h in check_hours())
    print(f"status     : {state['status']}")
    if state["status"] == "dirty":
        print(f"dirty for  : {dirty_for(state)}")
    print(f"last run   : {datetime.fromtimestamp(last):%Y-%m-%d %H:%M}" if last
          else "last run   : never")
    print(f"configured : {'yes' if configured() else 'NO'}")
    print(f"config     : {CONFIG}")
    print(f"criteria   : {criteria_path()}")
    print(f"claude     : {claude_bin() or 'NOT FOUND'}")
    print(f"camera     : {cfg('DEVICE')} @ {cfg('RESOLUTION')}, "
          f"rotate {cfg('ROTATE')}°, {cfg('SHOTS')} shots")
    print(f"photos     : {len(list(PHOTOS.glob('*.jpg')))} kept "
          f"({cfg('RETAIN_DAYS')}d retention)")
    print(f"schedule   : {hours} daily, hourly while dirty")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd")

    c = sub.add_parser("check", help="run a check (the timer entry point)")
    c.add_argument("--force", action="store_true",
                   help="check now regardless of the hour")
    c.add_argument("--dry-run", action="store_true",
                   help="capture and judge, print the verdict, send nothing")

    sub.add_parser("setup", help="resolve and save CHAT_ID from getUpdates")
    sub.add_parser("status", help="show current state and resolved config")

    a = ap.parse_args()
    if a.cmd == "setup":
        return run_setup()
    if a.cmd == "status":
        return run_status()
    if a.cmd == "check":
        return run_check(force=a.force, dry_run=a.dry_run)
    ap.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
