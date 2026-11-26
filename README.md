# Resi.io Video Stream Downloader

Extract `.m4s` video/audio streams from a browser-exported `.har` file or a
`chrome://net-export/` (`chrome-net-export-log.json`) capture and convert them
to `.mp4`.

## Requirements

- Google Chrome web browser
- Python 3
- [`ffmpeg`](https://ffmpeg.org/) (for converting `.m4s` to `.mp4`)

## Usage

### 1. Capture the Video Stream in Chrome

1. Decide on a capture method. There are two supported ways to capture using Chrome:
   1. Let Chrome cache the data and then export a .har file after the video has
      fully streamed. This sometimes does not work if the video is very large
      (multiple GB / 30 minutes+ of high-resolution video).
   2. Start a network capture before the video has started playing.
      * Note that if you use this method, you should not use the browser for
        other activities, or sensitive information could end up in the capture.
2. Open **Developer Tools** in Chrome and select the **Network** tab.
3. If using the network capture method (skip this step if using the .har
   method), open `chrome://net-export/` and select **"Include raw bytes"**,
   then start the capture.
4. Navigate to a webplayer page.
5. Click the gear, set quality to 720p.
6. Start playing the video.
7. Switch to the **Console** tab in Developer Tools and run:
   ```javascript
   document.getElementById('resi-video').playbackRate = 16;
   ```
   This increases playback speed to 16x. Let the video stream until the end
   (about 4 minutes for a 1-hour video).
8. To get a .har file, return to the **Network** tab, click the **Export HAR**
   button, and save the `.har` file.
   * If the `.har` file is empty, you'll need to try again using the network
     capture method.
9. If using the network capture method, go to `chrome://net-export/` and stop
   the capture.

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

resi.io streams generally use stream0 for video, and stream2 for audio.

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

### 3. Convert the `.m4s` video and audio streams to a single `.mp4` output file:

```bash
ffmpeg \
  -i control.resi.io.har.<uuid>.stream0.m4s \
  -i control.resi.io.har.<uuid>.stream2.m4s \
  -c:v copy \
  -c:a copy \
  output.mp4
```

All done!
