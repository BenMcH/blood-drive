#!/usr/bin/env python3
"""Best-effort local audio bridge for `blood-drive live --audio`.

PCM16 mono 24 kHz chunks only. Modes:
  --probe                 print JSON if recorder/player tools exist (exit 2 otherwise)
  --record-ms N           capture N ms from the microphone, print {"audio": "<b64>"}
  --play BASE64           play one base64 PCM16 chunk to the speaker

Recorder/player tools can be overridden with BLOOD_DRIVE_AUDIO_RECORDER and
BLOOD_DRIVE_AUDIO_PLAYER (executable name or command line with arguments).
No external Python packages are required.
"""
import argparse
import base64
import json
import os
import shlex
import shutil
import subprocess
import sys

RATE = 24000
CHANNELS = 1
WIDTH = 2
BYTES_PER_MS = RATE * CHANNELS * WIDTH // 1000


def pick_override(name, default):
    val = os.environ.get(name, "").strip()
    if val:
        parts = shlex.split(val)
        if parts:
            return parts, shutil.which(parts[0]) or (parts[0] if os.path.exists(parts[0]) else None)
    parts, exe = default
    return parts, shutil.which(exe)


def recorder_spec():
    overrides = [("BLOOD_DRIVE_AUDIO_RECORDER", None)]
    for env, _ in overrides:
        val = os.environ.get(env, "").strip()
        if val:
            parts = shlex.split(val)
            exe = shutil.which(parts[0]) or (parts[0] if os.path.exists(parts[0]) else None)
            return parts, exe
    candidates = [
        (["parecord", "--raw", "--format=s16le", "--rate=24000", "--channels=1", "--latency-msec=20"], "parecord"),
        (["arecord", "-q", "-f", "S16_LE", "-r", "24000", "-c", "1", "-t", "raw"], "arecord"),
        (["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "pulse", "-i", "default", "-f", "s16le", "-ar", "24000", "-ac", "1", "-"], "ffmpeg"),
    ]
    for parts, exe in candidates:
        path = shutil.which(exe)
        if path:
            parts = [path] + parts[1:]
            return parts, path
    return [], None


def player_spec():
    val = os.environ.get("BLOOD_DRIVE_AUDIO_PLAYER", "").strip()
    if val:
        parts = shlex.split(val)
        exe = shutil.which(parts[0]) or (parts[0] if os.path.exists(parts[0]) else None)
        return parts, exe
    candidates = [
        (["paplay", "--raw", "--format=s16le", "--rate=24000", "--channels=1"], "paplay"),
        (["aplay", "-q", "-f", "S16_LE", "-r", "24000", "-c", "1", "-t", "raw"], "aplay"),
        (["pw-play", "--format", "s16le", "--rate", "24000", "--channels", "1", "-"], "pw-play"),
        (["ffplay", "-nodisp", "-autoexit", "-loglevel", "error", "-f", "s16le", "-ar", "24000", "-ac", "1", "-"], "ffplay"),
    ]
    for parts, exe in candidates:
        path = shutil.which(exe)
        if path:
            parts = [path] + parts[1:]
            return parts, path
    return [], None


def probe():
    rec, rec_exe = recorder_spec()
    play, play_exe = player_spec()
    missing = []
    if not rec or not rec_exe:
        missing.append("microphone recorder (parecord/arecord/ffmpeg)")
    if not play or not play_exe:
        missing.append("speaker player (paplay/aplay/pw-play/ffplay)")
    if missing:
        print("missing audio tools: " + ", ".join(missing) + " (install them or leave --audio off)")
        return 2
    # Verify the microphone actually yields PCM; tools can exist without a device.
    proc = None
    try:
        import select
        proc = subprocess.Popen(rec, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        ready, _, _ = select.select([proc.stdout], [], [], 0.6)
        data = b""
        if ready:
            data = proc.stdout.read(480 * CHANNELS * WIDTH)
        if not data:
            print("microphone capture returned no audio (check microphone hardware/permissions)")
            return 2
    except Exception as exc:
        print("microphone capture probe failed: %s" % exc)
        return 2
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
    print(json.dumps({"ok": True, "recorder": rec_exe, "player": play_exe}))
    return 0


def record_chunk(ms):
    parts, exe = recorder_spec()
    if not parts or not exe:
        print("no microphone recorder available", flush=True)
        return 1
    want = max(BYTES_PER_MS, int(BYTES_PER_MS * ms))
    proc = None
    try:
        proc = subprocess.Popen(parts, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        data = bytearray()
        while len(data) < want:
            chunk = proc.stdout.read(want - len(data))
            if not chunk:
                break
            data.extend(chunk)
        if len(data) < want:
            print("microphone capture returned no audio (check microphone permissions/hardware)", flush=True)
            return 1
        print(json.dumps({"audio": base64.b64encode(bytes(data[:want])).decode("ascii")}), flush=True)
        return 0
    except Exception as exc:
        print("microphone capture failed: %s" % exc, flush=True)
        return 1
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


def play_chunk(b64):
    parts, exe = player_spec()
    if not parts or not exe:
        print("no speaker player available", flush=True)
        return 1
    try:
        raw = base64.b64decode(b64)
    except Exception:
        print("invalid base64 audio chunk", flush=True)
        return 1
    try:
        proc = subprocess.run(parts, input=raw, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5.0)
        return 0 if proc.returncode == 0 else 1
    except Exception as exc:
        print("audio playback failed: %s" % exc, flush=True)
        return 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--record-ms", type=int, default=100)
    ap.add_argument("--play", default=None)
    args = ap.parse_args()
    if args.probe:
        return probe()
    if args.play is not None:
        return play_chunk(args.play)
    return record_chunk(max(10, min(1000, args.record_ms)))


if __name__ == "__main__":
    sys.exit(main())
