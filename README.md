# MP4 Pixel Aspect Ratio Changer + Subtitle Remover

A simple Windows tool for fixing the pixel aspect ratio of MP4 videos and optionally removing embedded subtitles — all without re-encoding, so your files keep their original quality.

![Python](https://img.shields.io/badge/Python-3.11-blue)
![License](https://img.shields.io/badge/License-MIT-green)
![Platform](https://img.shields.io/badge/Platform-Windows%2010%2B-yellow)

## What It Does

This application lets you set the display aspect ratio of an MP4 file to the aspect ratio of your display by intelligently calculating the correct pixel aspect ratio and embedding that information into the MP4 file itself. You can stretch a video to fill the entire frame — removing those annoying black bars that crop up when a video's resolution doesn't align with your monitor's native ratio. (This only works if the black bars aren't hardcoded into the video itself.)

It can also strip out embedded subtitles in the same pass, so you get exactly the file you want every time.

## Features

- **No re-encoding** — Works directly on the MP4 container metadata. Your original video stays untouched.
- **Batch processing** — Drop as many files as you like and process them all at once.
- **Per-file settings** — Need different aspect ratios for individual files? Just switch to Individual mode and click the file to set its own value.
- **Subtitle removal** — Optional checkbox strips subtitle tracks alongside the aspect ratio fix.
- **Drag and drop** — Drop MP4 files or entire folders onto the main window.
- **Real-time progress** — Two smooth progress bars: one for each file, one for the overall batch.
- **Dark theme UI** — Easy on the eyes during long processing sessions.

## How To Use It

1. Open `MP4 Pixel Aspect Ratio Changer + Subtitle Remover.exe`.
2. Drag MP4 files onto the window or click **Browse**.
3. Enter your desired display aspect ratio (default: `16:9`). Use formats like `16:9`, `4:3`, or `2.35/1`.
4. *(Optional)* Switch to **Individual** mode and click a file in the list to assign it a different aspect ratio.
5. *(Optional)* Check **Remove Subtitles** if you want subtitles removed.
6. Click **Output Dir** to choose where processed files go.
7. Hit **Process**.

## How It Works

For readers who want the technical details — here's what happens under the hood for each file:

1. **Probe** — The tool runs `mp4box -info` on your MP4 file to read the video resolution (width × height) and detect any subtitle track IDs embedded in the container.

2. **Calculate PAR** — It derives the pixel aspect ratio using this formula:

   ```
   PAR = DAR / SAR
   ```

   Where **DAR** is your chosen display aspect ratio (e.g., `16:9`) and **SAR** (sample aspect ratio) is `width / height`. The result is reduced to a fraction with a denominator capped at 1000 — so for a `1920×1080` file targeting `16:9`, it might produce something like `256:81`.

3. **Write** — It calls `mp4box -add <input> -par <trackId>=<PAR> -new <output>` to embed the calculated PAR value into the MP4 container alongside subtitle removal (if requested). The video and audio streams are copied verbatim — zero re-encoding, no quality loss.

All of this happens in seconds because only metadata is touched, not the media data itself.

## Building From Source

You'll need:

- **Python 3.11+** (Windows)
- **PyInstaller**: `pip install pyinstaller`
- **pywin32**: `pip install pywin32`
- **MP4Box binaries** — place `mp4box.exe` and its DLLs in the same directory

```powershell
pyinstaller MP4_Pixel_Aspect_Ratio_Changer_Subtitle_Remover.spec
```

The executable will be in `dist\` — fully self-contained with everything bundled. You can also run directly with `python MP4_Pixel_Aspect_Ratio_Changer_Subtitle_Remover.py`.

## License

MIT — see [LICENSE](LICENSE) for details.

## Author

Built by [Mark112887](https://github.com/Mark112887).
