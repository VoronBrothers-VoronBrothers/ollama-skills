---
name: gui-grounding-adaptive
description: Adaptive GUI grounding on any PC window (Chrome or other apps): crop screenshot to the window geometry, let the grounding model find normalized 0..1000 coords, convert them with the window offset, click via CDP/xdotool, drag sliders, and verify the result. Use when the user wants a click/drag on a UI element without maximizing the window, or when other windows must stay open.
---

# Adaptive GUI grounding (click & drag, any window)

Do NOT maximize the window and do NOT guess coordinates yourself. The
grounding model (e.g. UI-TARS via `orchestrator.py` / `coord_model.py`)
returns only normalized `0..1000` coordinates **relative to the image it
received**. Everything below makes that image exactly the target window.

## 1. Identify the window (never maximize)

```bash
wmctrl -l                      # window IDs + titles
xwininfo -id <ID>              # Absolute upper-left X/Y, Width, Height
```

Record `offset=(X,Y)` and `size=(W,H)`. `Y` may be `-10` (titlebar off
screen) — clamp to `0` when cropping.

## 2. Crop the screenshot to the window

```bash
python3 ~/.ollama/skills/gui-grounding-adaptive/scripts/window_crop.py <ID> /tmp/crop.png
# prints: offset=(X,Y) crop=(W,H) -> /tmp/crop.png
```

`scrot` always takes the full 1920×1080 screen; the crop is what the
model sees. Do not send the full screen to the model — then 0..1000
maps to the whole desktop, not to the window, and clicks land offset by
the window position (incident 2027-01-01: window at X=421, click missed).

## 3. Grounding (model only — dry-run first)

**Fast path (preferred):** `glimmer_coords.py` — Ollama `fox-glimmer-view`
(`Modelfile_glimmer15_view`, already loaded on GPU + mmproj + draft).
Strict JSON-schema output (`{"x","y","found"}`), ~1–4 s/request, no
kilometre prompt — the schema enforces the shape; unsure -> `found=false`
and `0,0`. Range-checked in the script. Conservative on sliders/small
icons (often `found=false`) — then use `instructor_coords.py` (below).

**Instructor path (strict, retrying):** `instructor_coords.py` — Pydantic
schema + `field_validator` via `instructor.from_provider("ollama/fox-glimmer-view:latest")`;
the library re-asks until the answer strictly fits `{x,y,found}` in
[0,1000] (`max_retries=3`). Slower (13–36 s) but finds sliders/small
icons that `glimmer_coords.py` declines (copy-icon `(227,734)`, slider
`(996,190)` measured 2027-01-01). Use when `glimmer_coords.py` says
`found=false` on a clearly visible element.

```bash
cd /home/voron/VB-ollama/kb/external_coordinate_determination
python3 glimmer_coords.py --image /tmp/crop.png --target 'кнопка "Кнопка 9"' \
  --width <W> --height <H> --dry-run
# or, when glimmer declines:
python3 instructor_coords.py --image /tmp/crop.png --target '...' --width <W> --height <H> --dry-run
```

**Slow fallback (UI-TARS, CPU only):** **ALWAYS run via `bash_long` with
`timeout 280` — never plain `bash`.** The CPU model (`-ngl 0`) takes
~45–90 s per attempt (measured 2027-01-01) and up to 3 attempts; plain
`bash` times out at 40 s / 2 min and kills the run (observed twice: two
lost 2-min runs). Use `bash_long` with `timeout=300` and an inner
`timeout 280`:

```bash
# bash_long (timeout=300), inner timeout 280:
cd /home/voron/VB-ollama/kb/external_coordinate_determination
UI_TARS_SERVER_MODE=cli timeout 280 python3 orchestrator.py --target 'кнопка "Кнопка 9"' \
  --dry-run --image /tmp/crop.png --width <W> --height <H>
```

- `cli` mode (default) unloads the model on exit — no persistent server,
  no GPU OOM. `server`/`persistent` only if a second request is needed
  without reload.
- `found=False` / `NOT_FOUND` (exit 2) is normal — do not click.
- The model hallucinates on absent elements (e.g. vertical slider ->
  horizontal one, nonexistent button -> center). Verify before clicking.
- Parser (`coord_model._extract_xy`) accepts `(x, y)`, `[x, y]`, bare
  `x,y` and `x y` — do not retry on `unparseable` for those formats.
- `preserve=true` / `max_dim=0` in `view_image` are ignored by default
  (OOM guard); only `OLLAMA_AGENT_VIEW_IMAGE_ALLOW_PRESERVE=1` allows them.

## 4. Convert normalized -> real coordinates

The orchestrator already converts `x/1000*W`, `y/1000*H` (crop space).
To click on the **screen** (xdotool):

```text
screen_x = crop_x + offset_X
screen_y = crop_y + offset_Y
```

For Chrome via CDP, use **viewport** coordinates (crop space, no offset):
`x_viewport = crop_x`, `y_viewport = crop_y` (relative to the page,
not the window frame).

## 5. Click — prefer CDP for Chrome, xdotool otherwise

`xdotool mousemove/click` is unreliable in this environment: focus is
correct, but synthetic X11 events are ignored by Chrome (verified:
`button_0` and `button_9` both stayed `RESET`). Use CDP when Chrome is
launched with `--remote-debugging-port=9222`:

```bash
# Chrome (viewport coords from step 4)
python3 ~/.ollama/skills/gui-grounding-adaptive/scripts/cdp_click.py <x> <y>
```

For any other window (no CDP):

```bash
python3 ~/.ollama/skills/gui-grounding-adaptive/scripts/cdp_click.py ... # NO
xdotool mousemove <screen_x> <screen_y>; xdotool click 1   # fallback, may fail
```

If `xdotool` fails, verify by screenshot — do not assume the click landed.

## 6. Drag (sliders, drag-and-drop)

Drag needs a press, stepped moves, then release at the target — a single
`mousemove` + `click` does not move a slider thumb.

```bash
# Chrome (viewport coords): drag slider from thumb to target
python3 ~/.ollama/skills/gui-grounding-adaptive/scripts/drag.py <x1> <y1> <x2> <y2> --backend cdp --steps 20
# Any window (screen coords)
python3 ~/.ollama/skills/gui-grounding-adaptive/scripts/drag.py <x1> <y1> <x2> <y2> --backend xdotool --steps 20
```

For a slider, find the thumb (grounding on the track) and the target
position along the track (grounding on the track's end / value label),
then drag thumb -> target. Verify the value text changed after release.

## 7. Verify (mandatory)

After every click/drag, take a fresh screenshot (`scrot`) and check the
status / highlighted element / value text. Do not report success from
the model answer alone. If the status did not change, the click did not
land — retry with CDP (Chrome) or re-crop/re-ground.

## Pitfalls

- Full-screen screenshot -> model: offset error (window position).
- Maximizing to "fix" it: breaks the user's other open windows.
- `wmctrl -a` may make the Chrome window disappear — avoid it; use
  `wmctrl -r` only for resizing, and `xdotool windowactivate` only when
  focus is needed.
- Grounding model on GPU: keep it CPU-only (`cli`, `-ngl 0`) — the
  main model already occupies the GPU.
- Grounding via plain `bash` (40 s / 2-min timeout) kills the CPU model
  mid-run — always `bash_long` + `timeout 280` (see §3).
- `view_image` with `preserve=true` on a full screenshot: CUDA OOM.
  Use `max_dim=1280` for your own viewing.
