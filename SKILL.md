---
name: tiktok-render
description: One-command high-quality TikTok export from DaVinci Resolve. Renders the open timeline clean (Video 1 only, no audio), enhances it with Topaz Video AI (Proteus), copies the Resolve project and swaps Video 1 for the single enhanced clip under the user's overlays, renders that with audio, re-encodes with HandBrake (x265 RF 16), and drops the result in Google Drive. Use when the user is done editing and wants their TikTok rendered or exported ("render it", "do the topaz handbrake thing", "export for tiktok"), or types /tiktok-render.
---

# /tiktok-render

Automates the "high quality uploads on TikTok" method (Innarxi, https://www.youtube.com/watch?v=gF_-nwvilOQ): DaVinci Resolve -> Topaz Video AI -> back into Resolve -> HandBrake. Everything runs from `scripts/render.py`. Settings live in `config.json` (shared defaults) overridden by `config.local.json` (this machine, made by `--setup`, git-ignored).

`SKILL_DIR` below is the folder holding this file. Run the script with any Python 3.10+ (`python` on Windows, `python3` on macOS); it finds a Python build that can load Resolve's scripting library and re-runs itself under it.

## Pipeline

| Stage | What happens |
|---|---|
| `clean` | Turns off video tracks 2+ (overlays, adjustment clips, titles, outro), renders the whole timeline with no audio using Resolve preset **preset for topaz then handbrake** (AVI, uncompressed YUV 4:2:2 10-bit), then turns those tracks back on |
| `topaz` | Runs Topaz Video AI's engine headless with Topaz preset **back into divinci**: Proteus (prob-4), revert compression 50, recover details 40, sharpen 35, reduce noise 15, dehalo 0, anti-alias/deblur -100, recover original detail 20. Writes ProRes 422 HQ, deletes the big AVI |
| `place` | Saves and copies the Resolve project to `<project> - TOPAZ <stamp>`. In the copy: deletes the raw clips on Video 1, puts the single enhanced clip there at the timeline start (bin **Topaz Enhanced**). Upper tracks and every audio track stay as edited; stops if the audio would change. The original project is never edited |
| `final` | Renders the copy's timeline with audio using Resolve preset **after topaz for handbrake** (MP4, H.265 NVIDIA, AAC 320 kbps), then reopens the original project |
| `handbrake` | Re-encodes with HandBrake preset **quality tiktok method** (x265 slower, RF 16, same frame rate as source, constant, no filters/crop, AAC 160 kbps) -> `<output_dir>\<project> - <timeline> TIKTOK.mp4` |
| `drive` | Copies that file into Google Drive for desktop's **My Drive / TikTok Renders** so it reaches the user's phone. Skipped with a note if Drive for desktop isn't installed/signed in, or with `--no-drive` |

All four presets ship in `presets/` (the author's own settings). Renders use those files directly, so nobody has to recreate them by hand: Resolve presets are imported automatically if missing, and `--setup` also adds the Topaz and HandBrake presets to those apps so they show up there too. Every Resolve render is done at the timeline's resolution. If a Resolve preset can't be used on a machine (the final one needs an NVIDIA GPU for its H.265 encoder), that render is retried with built-in equivalents: uncompressed AVI / H.265 MP4 with AAC 48 kHz.

## First run on a machine

```bash
python "SKILL_DIR/scripts/render.py" --setup
```

It finds Resolve's scripting library (from the running Resolve, so open Resolve with any project first), Topaz Video AI, HandBrakeCLI and Google Drive for desktop, saves the paths to `config.local.json`, installs the bundled presets into Resolve, Topaz and the HandBrake app (the HandBrake app must be closed; its presets file gets a `.bak-tiktok-render` backup), and lists anything `MISSING`. For each missing item tell the user what it is and how to fix it; **ask before installing anything**:

- **HandBrakeCLI** (separate from the HandBrake app): Windows `winget install --id HandBrake.HandBrake.CLI --exact`; macOS `brew install handbrake`. Rerun `--setup`.
- **Topaz Video AI / models**: the user installs it, opens it once and signs in (never handle their password).
- **Resolve library not found**: Resolve must be open. External scripting must be enabled: Preferences > System > General > *External scripting using* = **Local**. The free version of Resolve may block external scripting; Studio works.
- **Google Drive for desktop** (optional): Windows `winget install --id Google.GoogleDrive --exact`; then the user signs in from its tray icon.

Ask where finished videos should go if they care; otherwise the default is `~/Videos/TikTok Renders`. Save a choice as `"output_dir"` in `config.local.json`.

## Rendering

1. Confirm the user is done editing and which timeline (default: the one open in Resolve). Resolve must be open with that project.
2. Preflight (changes nothing): `python "SKILL_DIR/scripts/render.py" --check`. Fix any `PROBLEM:` line. If it prints `WARNING: ... horizontal`, ask before rendering: TikToks are 1080x1920. To fix, duplicate the timeline and give the copy custom settings 1080x1920 (API: `SetSetting("useCustomSettings","1")`, `timelineResolutionWidth` 1080, `timelineResolutionHeight` 1920; mismatch mode *scale to fit*), then have the user check overlay positions.
3. Run it **in the background**; it takes roughly 15-30 min per minute of 60 fps video (Topaz and x265 *slower* are the slow parts):

   ```bash
   python "SKILL_DIR/scripts/render.py"
   ```

   Options: `--timeline "<name>"`, `--name "<base name>"`, `--out-dir <dir>`, `--no-drive`.
   Tell the user not to edit in Resolve while it runs: it switches between their project and the copy.
4. If a `DRIVE:` line was printed and a Google Drive connector is available, confirm the upload reached Drive: search for the file title and check the size matches the bytes printed. If it isn't there yet, Drive for desktop is still uploading; check again every minute or so for up to ~10 minutes. Never upload the video through a connector yourself; it's far too large.
5. Report: the `OUTPUT:` path and size, total time, the TOPAZ project name, and the Drive location (link if you have one). Remind them to turn on **More options > Upload HD** in TikTok before posting.

## Resuming and re-rendering

Each run prints a `Work dir:` containing `state.json`.

- Tweaked colour or gain in the TOPAZ copy (the method suggests lowering gain a touch, since Topaz brightens): `--from final --work-dir "<work dir>"`.
- A stage failed: fix it, then `--from <stage> --work-dir "<work dir>"`. Rerunning `place` makes a new TOPAZ copy.
- `--to place` stops so the user can grade the copy before `--from final`.

## Settings (`config.local.json` overrides `config.json`)

| Key | Meaning |
|---|---|
| `output_dir` | Where finished files go (work files go in `_work` under it) |
| `resolve_preset_clean`, `resolve_preset_final` | Resolve render preset names (empty = built-in settings) |
| `resolve_preset_clean_file`, `resolve_preset_final_file` | Preset XML imported when that name is missing; the file must be named `<preset name>.xml` |
| `topaz_preset_file` | Topaz Video AI preset JSON whose Enhance settings are used (empty = `topaz_enhance`) |
| `topaz_enhance` | Fallback Proteus sliders (model, compress, detail, sharpen, denoise, dehalo, deblur, recoverOriginalDetailValue) |
| `handbrake_preset_file`, `handbrake_preset_name` | HandBrake preset file and the preset name inside it |
| `handbrake_gui_preset` | Use a preset saved in the HandBrake app instead of the file |

Paths may be relative to the skill folder. To share different presets, replace the files in `presets/` (Resolve: Deliver page > preset menu > Export; Topaz: `C:\ProgramData\Topaz Labs LLC\Topaz Video AI\presets\`; HandBrake: Presets > Export).
| `drive_enabled`, `drive_folder` | Google Drive copy on/off and folder name inside My Drive |
| `keep_clean_avi` | Keep the uncompressed render after Topaz |
| `resolve_script_lib`, `topaz_dir`, `topaz_models`, `handbrake_cli`, `python` | Detected by `--setup`; edit only if detection is wrong |

## Things to know

- Only **Video 1** goes through Topaz. Effects applied directly to Video 1 clips (grades, OFX, zooms, speed ramps) get enhanced with the footage; anything on Video 2+ stays live on top. Effects the user doesn't want enhanced belong on Video 2+ or an adjustment clip.
- The whole timeline renders regardless of in/out marks.
- The enhanced ProRes stays in the work dir because the TOPAZ project links to it.
- Topaz slow-mo, stabilise, grain, HDR and motion blur from a preset file are not applied (a warning is printed). Topaz output settings in the preset are ignored; the intermediate is always ProRes 422 HQ.
- Tested on Windows 11 with Resolve Studio 20.3, Topaz Video AI 6.0.4 and HandBrakeCLI 1.11.2. macOS paths are included but untested.

## Troubleshooting

- **No Python could load Resolve's library**: install Python 3.12 or 3.13 from python.org, rerun `--setup`.
- **Can't reach DaVinci Resolve**: Resolve closed, or external scripting not set to Local (see First run).
- **Topaz fails with an auth/licence error**: open Topaz Video AI, sign in, `--from topaz --work-dir ...`.
- **Not enough disk space**: the uncompressed render is big (about 10 GB for 36 s of vertical 60 fps). Point `output_dir` at a bigger drive.
- **Linked audio changed** in `place`: Video 1 clips have linked audio that Resolve deleted with them. Unlink audio from those clips in the edit (or move the audio to its own track), then rerun from `place`.
