import argparse
import json
import queue
import sys
import threading
from datetime import datetime
from pathlib import Path

import numpy as np
import sounddevice as sd
import soundfile as sf
import webview

import processor as dsp

RECORDINGS_DIR = Path(__file__).parent / "recordings"
CONFIG_PATH    = Path(__file__).parent / "config.json"
CONFIG_KEYS    = ("input_device", "input_channels", "output_device", "output_channels")

# ── Device config ─────────────────────────────────────────────────────────────
# Devices are saved by name: PortAudio indices shift whenever an interface is
# plugged in or removed, names do not.

def load_config() -> dict | None:
    try:
        cfg = json.loads(CONFIG_PATH.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(cfg, dict):
        return None
    names_ok = all(isinstance(cfg.get(k), str) for k in ("input_device", "output_device"))
    chans_ok = all(isinstance(cfg.get(k), int) for k in ("input_channels", "output_channels"))
    return cfg if names_ok and chans_ok else None


def save_config(cfg: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2))


def find_device(name: str, kind: str, channels: int) -> int | None:
    """Index of the device called `name` with at least `channels` channels of `kind`."""
    for i, d in enumerate(sd.query_devices()):
        if d["name"] == name and d[f"max_{kind}_channels"] >= channels:
            return i
    return None


def list_devices() -> None:
    print("\nAvailable audio devices:")
    for i, d in enumerate(sd.query_devices()):
        tag = []
        if d["max_input_channels"] > 0:  tag.append("in")
        if d["max_output_channels"] > 0: tag.append("out")
        print(f"  [{i:2d}] {d['name']}  ({', '.join(tag)})")
    print()


def ask_device(label: str, kind: str) -> int:
    while True:
        raw = input(f"{label} device index: ").strip()
        try:
            idx = int(raw)
            d = sd.query_devices(idx)
        except (ValueError, sd.PortAudioError):
            print("  Invalid index, try again.")
            continue
        if d[f"max_{kind}_channels"] < 1:
            print(f"  Device {idx} has no {kind} channels — pick another.")
            continue
        return idx


def ask_channels(device_idx: int, kind: str) -> int:
    max_ch = sd.query_devices(device_idx)[f"max_{kind}_channels"]
    while True:
        raw = input(f"  Number of {kind} channels [1–{max_ch}]: ").strip()
        try:
            n = int(raw)
            if 1 <= n <= max_ch:
                return n
        except ValueError:
            pass
        print(f"  Enter a number between 1 and {max_ch}.")


def run_setup() -> tuple[int, int, int, int]:
    list_devices()
    in_idx  = ask_device("Input", "input")
    n_in    = ask_channels(in_idx, "input")
    out_idx = ask_device("Output", "output")
    n_out   = ask_channels(out_idx, "output")
    save_config({
        "input_device":    sd.query_devices(in_idx)["name"],
        "input_channels":  n_in,
        "output_device":   sd.query_devices(out_idx)["name"],
        "output_channels": n_out,
    })
    print("Device config saved to config.json")
    return in_idx, n_in, out_idx, n_out


def resolve_devices(force_setup: bool) -> tuple[int, int, int, int]:
    """Return (input index, input channels, output index, output channels)."""
    if force_setup:
        return run_setup()

    cfg = load_config()
    if cfg is None:
        return run_setup()

    n_in, n_out = cfg["input_channels"], cfg["output_channels"]
    in_idx  = find_device(cfg["input_device"],  "input",  n_in)
    out_idx = find_device(cfg["output_device"], "output", n_out)

    if in_idx is None or out_idx is None:
        missing = cfg["input_device"] if in_idx is None else cfg["output_device"]
        print(f"\nSaved device '{missing}' is not available — running setup.")
        return run_setup()

    print(f"\nUsing saved config — input: {cfg['input_device']} ({n_in}ch)")
    print(f"                    output: {cfg['output_device']} ({n_out}ch)")
    print("Run with --setup to change devices.\n")
    return in_idx, n_in, out_idx, n_out

# ── Recording ─────────────────────────────────────────────────────────────────

class Recorder:
    """Streams blocks to a 24-bit WAV from a writer thread.

    The audio callback only hands blocks over through a queue, so disk I/O
    never runs on the audio thread and memory use stays flat on long takes.
    """

    def __init__(self, sample_rate: int, channels: int):
        RECORDINGS_DIR.mkdir(exist_ok=True)
        timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        self.path = RECORDINGS_DIR / f"{timestamp}.wav"
        self._file = sf.SoundFile(
            self.path, mode="w", samplerate=sample_rate,
            channels=channels, subtype="PCM_24",
        )
        self._queue: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def push(self, block: np.ndarray) -> None:
        self._queue.put_nowait(block.copy())

    def _run(self) -> None:
        while (block := self._queue.get()) is not None:
            self._file.write(block)

    def close(self) -> None:
        self._queue.put(None)
        self._thread.join()
        self._file.close()
        print(f"Saved → {self.path}")

# ── Audio callback ────────────────────────────────────────────────────────────

def make_callback(n_in: int, n_out: int, recorder: Recorder | None):
    shared = min(n_in, n_out)

    def callback(indata, outdata, frames, time, status):
        if status:
            print(f"[sd] {status}")
        tmp = np.zeros((frames, n_out), dtype=np.float32)
        if n_in == 1:
            tmp[:] = indata          # mono input feeds every output channel
        else:
            tmp[:, :shared] = indata[:, :shared]
        dsp.process(tmp, outdata)
        if recorder is not None:
            recorder.push(outdata)

    return callback

# ── Webview API ───────────────────────────────────────────────────────────────

class Api:
    def get_params(self) -> str:
        return json.dumps(dsp.PARAMS, default=str)

    def get_state(self) -> str:
        return json.dumps(dsp.state)

    def set_param(self, name: str, value) -> None:
        spec = next((p for p in dsp.PARAMS if p[0] == name), None)
        if spec is None:
            return
        kind = spec[1]
        try:
            if kind in ("float", "int"):
                value = float(value) if kind == "float" else int(value)
                lo, hi = spec[3], spec[4]
                if lo is not None: value = max(lo, value)
                if hi is not None: value = min(hi, value)
            elif kind == "bool":
                value = bool(value)
            elif kind == "enum":
                value = str(value)
                if len(spec) > 5 and value not in spec[5]:
                    return
            else:
                return
        except (TypeError, ValueError):
            return
        dsp.state[name] = value

# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--record", action="store_true", help="Record processed output to recordings/")
    parser.add_argument("--setup",  action="store_true", help="Force device setup and save to config.json")
    args = parser.parse_args()

    sr = {{ cookiecutter.sample_rate }}
    bs = {{ cookiecutter.block_size }}

    in_idx, n_in, out_idx, n_out = resolve_devices(args.setup)

    # Open the stream before the window, so a bad device or sample rate is
    # reported here instead of behind a UI that claims to be streaming.
    recorder = None
    try:
        sd.check_input_settings(device=in_idx, channels=n_in, samplerate=sr, dtype="float32")
        sd.check_output_settings(device=out_idx, channels=n_out, samplerate=sr, dtype="float32")
        if args.record:
            recorder = Recorder(sr, n_out)
        stream = sd.Stream(
            samplerate=sr,
            blocksize=bs,
            device=(in_idx, out_idx),
            channels=(n_in, n_out),
            dtype="float32",
            callback=make_callback(n_in, n_out, recorder),
        )
        stream.start()
    except (sd.PortAudioError, ValueError) as err:
        if recorder is not None:
            recorder.close()
        sys.exit(
            f"Could not start the audio stream at {sr} Hz: {err}\n"
            "Check that both devices support this sample rate, or run with --setup."
        )

    msg = f"Streaming — SR {sr} Hz, block {bs}  |  {n_in}in → {n_out}out"
    if recorder is not None:
        msg += "  |  recording... (close the window to stop and save)"
    print(f"\n{msg}")

    html = (Path(__file__).parent / "ui" / "index.html").read_text()
    webview.create_window(
        {{ cookiecutter.project_name | jsonify }},
        html=html,
        js_api=Api(),
        width=480,
        height=520,
        resizable=True,
    )

    try:
        webview.start()
    except KeyboardInterrupt:
        pass
    finally:
        stream.stop()
        stream.close()
        if recorder is not None:
            recorder.close()


if __name__ == "__main__":
    main()
