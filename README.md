# Resi.io Video Stream Downloader

Extract `.m4s` video/audio streams from a browser-exported `.har` file or a
`chrome://net-export/` (`chrome-net-export-log.json`) capture and convert them
to `.mp4`.

## Requirements

- Python 3
- [`ffmpeg`](https://ffmpeg.org/) (for converting `.m4s` to `.mp4`)

## Usage

### 1. Capture the Video Stream in Chrome

1. Open **Developer Tools** in Chrome and select the **Network** tab.
2. Navigate to a webplayer page.
3. Click the gear, set quality to 720p
4. Start playing the video.
5. Switch to the **Console** tab in Developer Tools and run:
   ```javascript
   document.getElementById('resi-video').playbackRate = 16;
   ```
   This increases playback speed to 16x. Let the video stream until the end
   (about 4 minutes for a 1-hour video).
6. Return to the **Network** tab, click the **Export HAR** button, and save the
   `.har` file.

   (Sometimes if the .har is too big, Chrome will not be able to save it. You
   can either pick a lower quality to reduce the size, or capture via
   `chrome://net-export/` with **"Include raw bytes"** enabled and pass the
   resulting `chrome-net-export-log.json` to `extract_video.py`.)

### 2. Extract the `.m4s` Stream

**Interactive mode** (analyzes the `.har` file, lists all detected UUID + stream
pairs with their sizes in MB sorted largest-first, and prompts you to choose):

```bash
./extract_video.py control.resi.io.har
```

**Non-interactive mode** (specify the UUID and stream index directly):

```bash
./extract_video.py control.resi.io.har --uuid <UUID> --stream 0 -o output.m4s
```

#### CLI Options

| Option | Description |
| --- | --- |
| `input_file` | Path to the input `.har` or `chrome-net-export-log.json` file |
| `output_file` | Optional output `.m4s` path (default: `<input_file>.<uuid>.stream<id>.m4s`) |
| `-o`, `--output` | Output `.m4s` file path (default: `<input_file>.<uuid>.stream<id>.m4s`) |
| `-u`, `--uuid` | Video UUID to extract (combine with `--stream` for non-interactive mode) |
| `-s`, `--stream` | Stream index to extract, e.g. `0` or `1` (combine with `--uuid` for non-interactive mode) |
| `-f`, `--format` | Input file format: `auto`, `har`, or `netlog` (default: `auto`) |
| `--scan-limit-mb` | Max MB to scan during interactive discovery (default: `256`; `0` for full scan) |
| `--progress-interval` | Seconds between progress updates during extraction (default: `1.0`; `0` to disable) |

### 3. Convert the video and audio streams to a single `.mp4` output file:

```bash
ffmpeg \
  -i control.resi.io.har.<uuid>.stream0.m4s \
  -i control.resi.io.har.<uuid>.stream2.m4s \
  -c:v copy \
  -c:a copy \
  output.mp4
```

All done!
