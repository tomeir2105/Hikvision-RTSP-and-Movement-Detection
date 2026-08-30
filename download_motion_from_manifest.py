import argparse
import csv
import html
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cv2


@dataclass
class ManifestClip:
    index: int
    start_utc: datetime
    end_utc: datetime
    playback_uri: str


@dataclass
class Motion:
    start_utc: datetime
    end_utc: datetime
    max_motion_percent: float


def parse_utc(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt.astimezone(timezone.utc)


def utc_tag(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def load_manifest(path: Path) -> list[ManifestClip]:
    clips: list[ManifestClip] = []
    with path.open(newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            clips.append(
                ManifestClip(
                    index=int(row["Index"]),
                    start_utc=parse_utc(row["StartUtc"]),
                    end_utc=parse_utc(row["EndUtc"]),
                    playback_uri=row["PlaybackURI"],
                )
            )
    return clips


def curl_download(camera: str, user: str, password: str, playback_uri: str, out_file: Path) -> None:
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<downloadRequest>\n"
        f"  <playbackURI>{html.escape(playback_uri)}</playbackURI>\n"
        "</downloadRequest>\n"
    )
    cmd = [
        "curl.exe",
        "--digest",
        "-u",
        f"{user}:{password}",
        "--connect-timeout",
        "5",
        "--max-time",
        "0",
        "--fail",
        "--location",
        "--silent",
        "--show-error",
        "-H",
        "Content-Type: application/xml",
        "-X",
        "POST",
        "--data-binary",
        "@-",
        "-o",
        str(out_file),
        f"http://{camera}/ISAPI/ContentMgmt/download",
    ]
    subprocess.run(cmd, input=body, text=True, check=True)


def detect_motion(
    movie: Path,
    clip: ManifestClip,
    sample_fps: float,
    resize_width: int,
    threshold: int,
    min_area_percent: float,
    min_duration: float,
    merge_gap: float,
    pre_buffer: float,
    post_buffer: float,
) -> list[Motion]:
    cap = cv2.VideoCapture(str(movie))
    if not cap.isOpened():
        print(f"WARNING: OpenCV could not read {movie}", flush=True)
        return []

    fps = cap.get(cv2.CAP_PROP_FPS) or 20.0
    frames = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
    duration = frames / fps if frames else (clip.end_utc - clip.start_utc).total_seconds()
    sample_every = max(1, int(round(fps / sample_fps)))

    previous = None
    active: Motion | None = None
    found: list[Motion] = []
    frame_index = 0

    while True:
        ok, frame = cap.read()
        if not ok:
            break

        if frame_index % sample_every:
            frame_index += 1
            continue

        elapsed = frame_index / fps
        if resize_width and frame.shape[1] > resize_width:
            scale = resize_width / frame.shape[1]
            frame = cv2.resize(frame, (resize_width, int(frame.shape[0] * scale)))

        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        gray = cv2.GaussianBlur(gray, (21, 21), 0)

        if previous is None:
            previous = gray
            frame_index += 1
            continue

        diff = cv2.absdiff(previous, gray)
        _, mask = cv2.threshold(diff, threshold, 255, cv2.THRESH_BINARY)
        mask = cv2.dilate(mask, None, iterations=2)
        motion_percent = (cv2.countNonZero(mask) / mask.size) * 100.0
        has_motion = motion_percent >= min_area_percent
        now = clip.start_utc + timedelta(seconds=elapsed)

        if has_motion and active is None:
            active = Motion(
                start_utc=max(clip.start_utc, now - timedelta(seconds=pre_buffer)),
                end_utc=min(clip.end_utc, now + timedelta(seconds=post_buffer)),
                max_motion_percent=motion_percent,
            )
        elif has_motion and active is not None:
            active.end_utc = min(clip.end_utc, now + timedelta(seconds=post_buffer))
            active.max_motion_percent = max(active.max_motion_percent, motion_percent)
        elif not has_motion and active is not None:
            if (active.end_utc - active.start_utc).total_seconds() >= min_duration:
                found.append(active)
            active = None

        previous = gray
        frame_index += 1

    if active is not None and (active.end_utc - active.start_utc).total_seconds() >= min_duration:
        found.append(active)

    cap.release()
    return merge(found, timedelta(seconds=merge_gap))


def merge(items: list[Motion], gap: timedelta) -> list[Motion]:
    if not items:
        return []
    items.sort(key=lambda item: item.start_utc)
    merged = [items[0]]
    for item in items[1:]:
        prev = merged[-1]
        if item.start_utc <= prev.end_utc + gap:
            prev.end_utc = max(prev.end_utc, item.end_utc)
            prev.max_motion_percent = max(prev.max_motion_percent, item.max_motion_percent)
        else:
            merged.append(item)
    return merged


def interval_playback_uri(camera: str, track: str, motion: Motion) -> str:
    return (
        f"rtsp://{camera}/Streaming/tracks/{track}/"
        f"?starttime={utc_tag(motion.start_utc)}&endtime={utc_tag(motion.end_utc)}"
        f"&name=motion_{utc_tag(motion.start_utc)}_{utc_tag(motion.end_utc)}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Download camera segments temporarily, keep only motion clips.")
    parser.add_argument("--camera", default="192.168.1.117")
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", required=True)
    parser.add_argument("--track", default="101")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--temp-dir", type=Path, default=Path(".motion_tmp"))
    parser.add_argument("--sample-fps", type=float, default=1.0)
    parser.add_argument("--resize-width", type=int, default=640)
    parser.add_argument("--threshold", type=int, default=25)
    parser.add_argument("--min-area", type=float, default=0.25)
    parser.add_argument("--min-duration", type=float, default=1.5)
    parser.add_argument("--merge-gap", type=float, default=8.0)
    parser.add_argument("--pre-buffer", type=float, default=5.0)
    parser.add_argument("--post-buffer", type=float, default=8.0)
    parser.add_argument("--exact-download", action="store_true", help="Try to download exact motion ranges instead of keeping native camera segments")
    args = parser.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    args.temp_dir.mkdir(parents=True, exist_ok=True)
    intervals_csv = args.out_dir / "motion_intervals.csv"

    clips = load_manifest(args.manifest)
    all_motion: list[Motion] = []

    with intervals_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["clip_index", "start_utc", "end_utc", "duration_seconds", "max_motion_percent", "file"],
        )
        writer.writeheader()

        for clip in clips:
            temp_file = args.temp_dir / f"scan_{clip.index:04d}.mp4"
            print(f"[{clip.index}/{len(clips)}] downloading temp segment", flush=True)
            curl_download(args.camera, args.user, args.password, clip.playback_uri, temp_file)

            motions = detect_motion(
                movie=temp_file,
                clip=clip,
                sample_fps=args.sample_fps,
                resize_width=args.resize_width,
                threshold=args.threshold,
                min_area_percent=args.min_area,
                min_duration=args.min_duration,
                merge_gap=args.merge_gap,
                pre_buffer=args.pre_buffer,
                post_buffer=args.post_buffer,
            )
            print(f"[{clip.index}/{len(clips)}] found {len(motions)} motion interval(s)", flush=True)

            kept_segment_file = None
            if motions and not args.exact_download:
                kept_segment_file = args.out_dir / (
                    f"{clip.index:04d}_segment_{utc_tag(clip.start_utc)}-{utc_tag(clip.end_utc)}_motion.mp4"
                )
                print(f"  keeping native segment {kept_segment_file.name}", flush=True)
                temp_file.replace(kept_segment_file)

            for motion in motions:
                if args.exact_download:
                    out_file = args.out_dir / f"{len(all_motion) + 1:04d}_{utc_tag(motion.start_utc)}-{utc_tag(motion.end_utc)}.mp4"
                    print(f"  saving exact motion clip {out_file.name}", flush=True)
                    curl_download(
                        args.camera,
                        args.user,
                        args.password,
                        interval_playback_uri(args.camera, args.track, motion),
                        out_file,
                    )
                else:
                    out_file = kept_segment_file
                writer.writerow(
                    {
                        "clip_index": clip.index,
                        "start_utc": motion.start_utc.isoformat(),
                        "end_utc": motion.end_utc.isoformat(),
                        "duration_seconds": round((motion.end_utc - motion.start_utc).total_seconds(), 2),
                        "max_motion_percent": round(motion.max_motion_percent, 4),
                        "file": str(out_file) if out_file else "",
                    }
                )
                f.flush()
                all_motion.append(motion)

            temp_file.unlink(missing_ok=True)

    print(f"Done. Kept {len(all_motion)} motion clip(s). CSV: {intervals_csv}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
