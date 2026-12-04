# python-webview-cookiecutter

A [cookiecutter](https://cookiecutter.readthedocs.io) template for spinning up a Python DSP prototyping environment, fast and convenient.

Parameters are exposed to a simple, clean webview UI automatically. DSP logic lives in a single file. No boilerplate to write, no UI to wire up — just start building.

---

## Requirements

- [uv](https://docs.astral.sh/uv/)
- [cookiecutter](https://cookiecutter.readthedocs.io) — `uv tool install cookiecutter`
- macOS or Linux (on Linux the generated project installs pywebview's Qt backend)

## Usage

```bash
cookiecutter gh:vewilya/python-webview-cookiecutter
cd your-project-slug
uv sync
uv run main.py
```

You are asked for a project name, a subtitle, a sample rate (44.1 / 48 / 88.2 / 96 kHz) and a block size (64–1024). The folder name is derived from the project name.

## What you get

- `main.py` — audio stream setup + webview launch, with optional `--record` and `--setup` flags
- `processor.py` — define your parameters and DSP logic here, nothing else needed
- `ui/index.html` — UI generated automatically from your parameter definitions
- `config.json` — saved device config (by device name), prompted on first run or with `--setup`
- `recordings/` — timestamped 24-bit WAV output via `--record`, written to disk while streaming
- `.zed/tasks.json` — ready-to-run tasks for Zed editor

## Adding parameters

Open `processor.py` and edit `PARAMS`. The webview builds itself from this list at runtime:

```python
# Format: (name, type, default, min, max)          for float / int
#         (name, "bool", default, None, None)       for toggle
#         (name, "enum", default, None, None, [...]) for dropdown

PARAMS = [
    ("input_gain",  "float", 0.0, -24.0, 24.0),
    ("feedback",    "float", 0.0,   0.0,  1.0),
    ("bypass",      "bool",  False, None, None),
]
```

Then implement your algorithm in `process()` — and that's it.
