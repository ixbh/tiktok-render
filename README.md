# tiktok-render

A [Claude Code](https://claude.com/claude-code) skill that turns a finished DaVinci Resolve edit into a sharp, TikTok-ready upload with one command:

**DaVinci Resolve → Topaz Video AI → back into Resolve → HandBrake → Google Drive**

It automates the method from Innarxi's [HIGH QUALITY UPLOADS ON TIKTOK VIDEOS | DAVINCI RESOLVE TUTORIAL](https://www.youtube.com/watch?v=gF_-nwvilOQ). The idea is to keep the footage as clean as possible before the AI enhancement, then encode it so TikTok's compression has less to destroy. The skill does every step of that for you.

**The presets come with it.** The repo includes ixbh's Resolve, Topaz and HandBrake presets (in `presets/`), tuned on vertical 60 fps DJI footage. Setup installs them into your apps, so you don't have to make anything by hand.

## What it does, step by step

When you're done editing, leave Resolve open on your timeline and tell Claude "render it" (or type `/tiktok-render`). Then:

1. **Checks your setup.** Resolve has to be reachable, Topaz and HandBrakeCLI have to be installed, and there has to be enough disk space. It also warns if your timeline is horizontal; TikTok wants 1080×1920.
2. **Clean render from Resolve.** It switches off every video track above Video 1 (overlays, adjustment clips, titles, outros) and renders the timeline with no audio, using the Resolve preset **preset for topaz then handbrake** (uncompressed 10-bit AVI). Then it switches those tracks back on. This gives Topaz only the footage, with nothing on top.
3. **Topaz enhancement.** It runs Topaz Video AI's engine in the background with the Topaz preset **back into divinci**: Proteus model, revert compression 50, recover details 40, sharpen 35, reduce noise 15, dehalo 0, anti-alias/deblur −100, recover original detail 20. The output is ProRes 422 HQ, so nothing is lost before the next step. Afterwards it deletes the huge AVI.
4. **Back into Resolve, in a copy of your project.** It copies your Resolve project as `<project> - TOPAZ <date-time>`. In the copy, it deletes the raw clips on Video 1 and puts the single enhanced clip in their place. Your overlays, outro and all audio stay exactly where you put them. Your original project is never edited.
5. **Final render with audio** from the copy, using the Resolve preset **after topaz for handbrake** (H.265 MP4 with NVIDIA's encoder, AAC 320 kbps). Then it reopens your original project. If your PC has no NVIDIA GPU, it automatically uses Resolve's regular H.265 encoder instead.
6. **HandBrake.** It re-encodes with the HandBrake preset **quality tiktok method**: x265 *slower*, constant quality 16, same frame rate as the source (constant), no filters, no crop, AAC 160 kbps. The result is `<project> - <timeline> TIKTOK.mp4`, the file you post.
7. **Google Drive (optional).** It copies the file into **My Drive / TikTok Renders**, so you can open it on your phone and post it. If you have a Google Drive connector in Claude, Claude checks that the upload actually arrived.

Before posting, turn on **More options → Upload HD** in TikTok.

## Requirements

| What | Notes |
|---|---|
| **DaVinci Resolve Studio** | Tested on 20.3. Turn on Preferences → System → General → *External scripting using* = **Local**. The free version of Resolve may block external scripting. |
| **Topaz Video AI** | Tested on 6.0.4. Open it once and sign in, so the engine is licensed and the Proteus model is downloaded. |
| **HandBrakeCLI** | The command-line HandBrake. It's separate from the HandBrake app. Windows: `winget install --id HandBrake.HandBrake.CLI --exact`. macOS: `brew install handbrake` |
| **Python 3.10+** | Any version is enough to start. The script finds a Python that can load Resolve's scripting library (on some PCs 3.11 crashes; 3.12/3.13 works) and uses that. |
| **Claude Code** | To use it as a skill. You can also run the script yourself; see below. |
| Google Drive for desktop | Optional. Only needed for the upload step. Windows: `winget install --id Google.GoogleDrive --exact` |
| Disk space | The uncompressed render is big: about 10 GB for 36 s of vertical 60 fps video. |

Tested on Windows 11. macOS paths are included but untested.

## Install

Clone it into your Claude Code skills folder:

```bash
git clone <this repo URL> ~/.claude/skills/tiktok-render
```

(On Windows that's `C:\Users\<you>\.claude\skills\tiktok-render`.)

Then open Resolve and run the setup once. You can also just ask Claude to "set up tiktok-render":

```bash
python ~/.claude/skills/tiktok-render/scripts/render.py --setup
```

Setup does three things:
- Finds Resolve, Topaz, HandBrakeCLI and Google Drive, and saves their paths to `config.local.json`. That file only exists on your machine and isn't committed.
- Installs the presets: the two Resolve render presets, the Topaz preset, and the HandBrake preset. Close the HandBrake app first; your existing HandBrake presets get backed up.
- Lists anything that's missing and how to fix it.

## Use

With Claude Code: open your timeline in Resolve, then say **"render it"** or type **`/tiktok-render`**.

Without Claude:

```bash
python ~/.claude/skills/tiktok-render/scripts/render.py --check   # preflight, changes nothing
python ~/.claude/skills/tiktok-render/scripts/render.py           # full run
```

Options: `--timeline "<name>"`, `--name "<file name>"`, `--out-dir <folder>`, `--no-drive`.

Each run prints a **work dir**. To redo only the last steps (for example after lowering the gain in the TOPAZ copy, since Topaz tends to brighten footage):

```bash
python .../render.py --from final --work-dir "<work dir>"
```

## Using your own presets instead

Put any of these in `config.local.json`:

```json
{
  "output_dir": "D:\\Videos\\TikTok",
  "resolve_preset_clean": "my clean AVI preset",
  "resolve_preset_final": "my H.265 preset",
  "topaz_preset_file": "C:\\ProgramData\\Topaz Labs LLC\\Topaz Video AI\\presets\\my preset.json",
  "handbrake_gui_preset": "my HandBrake preset"
}
```

The full list of keys is in [SKILL.md](SKILL.md#settings-configlocaljson-overrides-configjson). To change what everyone gets, replace the files in `presets/` instead.

## Good to know

- **Only Video 1 goes through Topaz.** Effects applied directly to Video 1 clips get enhanced along with the footage. Anything on Video 2 and up stays sharp on top. If you don't want an effect enhanced, put it on an upper track or an adjustment clip.
- If clips on Video 1 have **linked audio**, deleting them in the copy could remove that audio. The skill checks for this and stops if any audio would change.
- Rough timing: 15–30 minutes per minute of 60 fps vertical video. Topaz and the x265 *slower* encode are the slow parts.
- Keep the TOPAZ project and its work dir if you might re-export; the project links to the enhanced clip in that folder.

## License

MIT. The method and settings are from Innarxi's video linked above.
