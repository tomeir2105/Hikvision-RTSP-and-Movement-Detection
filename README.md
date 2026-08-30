# Hikvision RTSP and Movement Detection

This project is designed for Hikvision cameras. It helps download recorded video from a specific time range, analyze the footage, and identify or export only the video segments that contain motion.

Utilities for working with Hikvision camera playback:

- Pull recorded clips from a Hikvision camera into a local folder.
- Detect motion intervals in downloaded video files.
- Scan RTSP playback directly and download only motion clips.
- Download temporary clips from a Hikvision manifest, keep only segments with motion, and write a CSV report.

## Use Cases

- Review overnight or morning camera footage without watching hours of quiet video.
- Export only motion-triggered clips for security review, evidence collection, or incident follow-up.
- Build a CSV timeline of detected movement with UTC start and end times.
- Reduce storage usage by keeping motion segments instead of full camera downloads.
- Tune motion sensitivity for different scenes, such as driveways, entrances, yards, or low-light footage.

## Requirements

- Windows PowerShell, for `hikvision_pull_morning.ps1`
- Python 3.10 or newer
- OpenCV for Python
- `curl.exe`
- Network access to the Hikvision camera

Install Python dependencies:

```powershell
pip install -r requirements.txt
```

## Project Folders

The scripts create the folders they need before writing files:

- `--out-dir` folders for downloaded motion clips and interval CSV files
- `--temp-dir` folders for temporary camera downloads
- `--snapshots` folders for optional motion snapshot images

Generated folders and media files are ignored by Git.

## Project Files

- `hikvision_pull_morning.ps1`: PowerShell helper that searches the Hikvision camera for recorded clips in a time range, writes `manifest.csv`, checks available disk space, and downloads the matching clips.
- `detect_motion.py`: Scans local video files or folders with OpenCV and writes detected motion intervals to a CSV file. It can also save snapshot images for detected motion.
- `pull_motion_only.py`: Connects directly to Hikvision RTSP playback, detects motion in the requested time window, writes a motion interval CSV, and optionally downloads only the detected motion clips.
- `download_motion_from_manifest.py`: Reads a manifest created from the camera search, downloads each clip temporarily, detects motion, and keeps only clips or exact ranges that contain motion.
- `requirements.txt`: Lists the Python dependency needed by the motion detection scripts.
- `.gitignore`: Keeps generated videos, camera output folders, temporary files, snapshots, reports, credentials, and Python cache files out of Git.
- `README.md`: Documents setup, usage, generated folders, project files, and tuning options.

## Scripts

### Pull a Time Range from the Camera

Creates a manifest and downloads all camera clips in a time range.

```powershell
.\hikvision_pull_morning.ps1 `
  -Camera 192.168.1.117 `
  -User admin `
  -Password "your-password" `
  -Track 101 `
  -Start "2026-08-24T05:30:00+02:00" `
  -End "2026-08-24T08:00:00+02:00" `
  -OutDir ".\hikvision_2026-08-24_0530-0800"
```

Use `-PlanOnly` to create the manifest and estimate required disk space without downloading the videos.

### Detect Motion in Local Video Files

Scans a video file or folder of videos and writes motion intervals to CSV.

```powershell
python .\detect_motion.py .\hikvision_2026-08-24_0530-0800 `
  --output .\motion_intervals.csv `
  --snapshots .\snapshots
```

### Scan RTSP Playback and Download Motion Only

Scans a camera playback window and downloads only detected motion intervals.

```powershell
python .\pull_motion_only.py `
  --camera 192.168.1.117 `
  --user admin `
  --password "your-password" `
  --track 101 `
  --start "2026-08-24T05:30:00+02:00" `
  --end "2026-08-24T08:00:00+02:00" `
  --out-dir .\hikvision_motion_only
```

Add `--scan-only` to write the interval CSV without downloading clips.

### Keep Motion from an Existing Manifest

Downloads each manifest clip to a temporary folder, scans it, and keeps only clips that contain motion.

```powershell
python .\download_motion_from_manifest.py `
  --password "your-password" `
  --manifest .\hikvision_2026-08-24_0530-0800\manifest.csv `
  --out-dir .\hikvision_motion_only
```

## Motion Tuning

The Python scripts expose these common tuning options:

- `--sample-fps`: how many frames per second to inspect
- `--resize-width`: resize frames before detection for faster scanning
- `--threshold`: pixel-difference threshold
- `--min-area`: minimum changed frame area percentage
- `--min-duration`: ignore shorter motion bursts
- `--merge-gap`: merge nearby detections
- `--pre-buffer` and `--post-buffer`: include time before and after detected motion

## Notes

Do not commit camera passwords, downloaded videos, temporary scan folders, or generated reports. The `.gitignore` is set up to exclude common local outputs from these scripts.
