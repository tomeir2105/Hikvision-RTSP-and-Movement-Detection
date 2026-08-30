import argparse
import csv
import html
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cv2


@dataclass
class Interval:
    start: datetime
    end: datetime
    max_motion_percent: float


def parse_camera_time(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("Use an offset in camera time, for example 2026-08-24T05:30:00+02:00")
    return dt


def utc_tag(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def merge_intervals(intervals: list[Interval], merge_gap: timedelta) -> list[Interval]:
    if not intervals:
        return []

    intervals.sort(key=lambda item: item.start)
    merged = [intervals[0]]
    for current in intervals[1:]:
        previous = merged[-1]
        if current.start <= previous.end + merge_gap:
            previous.end = max(previous.end, current.end)
            previous.max_motion_percent = max(previous.max_motion_percent, current.max_motion_percent)
        else:
            merged.append(current)
    return merged


def scan_rtsp_motion(
    rtsp_url: str,
    start_utc: datetime,
    end_utc: datetime,
    sample_fps: float,
    resize_width: int,
    threshold: int,
    min_area_percent: float,
    min_duration: float,
    merge_gap: float,
    pre_buffer: float,
    post_buffer: float,
) -> list[Interval]:
    cap = cv2.VideoCapture(rtsp_url)
    if not cap.isOpened():
        raise RuntimeError("Could not open RTSP playback stream")

    fps = cap.get(cv2.CAP_PROP_FPS) or 20.0
    sample_every = max(1, int(round(fps / sample_fps)))
    min_area_ratio = min_area_percent / 100.0
    total_seconds = (end_utc - start_utc).total_seconds()

    previous = None
    active: Interval | None = None
    intervals: list[Interval] = []
    frame_index = 0
    next_progress_second = 60

    print(f"RTSP opened at {fps:.2f} fps; sampling every {sample_every} frame(s)", flush=True)

    while True:
        ok, frame = cap.read()
        if not ok:
            break

        if frame_index % sample_every:
            frame_index += 1
            continue

        elapsed = frame_index / fps
        if elapsed > total_seconds + 5:
            break
        if elapsed >= next_progress_second:
            print(
                f"scanned {elapsed / 60:.1f}/{total_seconds / 60:.1f} minutes; "
                f"intervals so far: {len(intervals)}",
                flush=True,
            )
            next_progress_second += 60

        if resize_width and frame.shape[1] > resize_width:
            ratio = resize_width / frame.shape[1]
            frame = cv2.resize(frame, (resize_width, int(frame.shape[0] * ratio)))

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

        now = start_utc + timedelta(seconds=elapsed)
        if has_motion and active is None:
            active = Interval(
                start=max(start_utc, now - timedelta(seconds=pre_buffer)),
                end=min(end_utc, now + timedelta(seconds=post_buffer)),
                max_motion_percent=motion_percent,
            )
        elif has_motion and active is not None:
            active.end = min(end_utc, now + timedelta(seconds=post_buffer))
            active.max_motion_percent = max(active.max_motion_percent, motion_percent)
        elif not has_motion and active is not None:
            if (active.end - active.start).total_seconds() >= min_duration:
                intervals.append(active)
                print(
                    f"motion {iso_utc(active.start)} -> {iso_utc(active.end)} "
                    f"({active.max_motion_percent:.3f}%)",
                    flush=True,
                )
            active = None

        previous = gray
        frame_index += 1

    if active is not None and (active.end - active.start).total_seconds() >= min_duration:
        intervals.append(active)
        print(
            f"motion {iso_utc(active.start)} -> {iso_utc(active.end)} "
            f"({active.max_motion_percent:.3f}%)",
            flush=True,
        )

    cap.release()
    return merge_intervals(intervals, timedelta(seconds=merge_gap))


def write_intervals(path: Path, intervals: list[Interval]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["start_utc", "end_utc", "duration_seconds", "max_motion_percent"])
        writer.writeheader()
        for interval in intervals:
            writer.writerow(
                {
                    "start_utc": iso_utc(interval.start),
                    "end_utc": iso_utc(interval.end),
                    "duration_seconds": round((interval.end - interval.start).total_seconds(), 2),
                    "max_motion_percent": round(interval.max_motion_percent, 4),
                }
            )


def download_interval(camera: str, user: str, password: str, track: str, interval: Interval, out_file: Path) -> None:
    playback_uri = (
        f"rtsp://{camera}/Streaming/tracks/{track}/"
        f"?starttime={utc_tag(interval.start)}&endtime={utc_tag(interval.end)}"
        f"&name=motion_{utc_tag(interval.start)}_{utc_tag(interval.end)}"
    )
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Find motion in Hikvision playback and download only motion intervals.")
    parser.add_argument("--camera", default="192.168.1.117")
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", required=True)
    parser.add_argument("--track", default="101")
    parser.add_argument("--start", required=True, help="Camera-local ISO time, for example 2026-08-24T05:30:00+02:00")
    parser.add_argument("--end", required=True, help="Camera-local ISO time, for example 2026-08-24T08:00:00+02:00")
    parser.add_argument("--out-dir", type=Path, default=Path("hikvision_motion_only"))
    parser.add_argument("--sample-fps", type=float, default=1.0)
    parser.add_argument("--resize-width", type=int, default=640)
    parser.add_argument("--threshold", type=int, default=25)
    parser.add_argument("--min-area", type=float, default=0.25, help="Changed frame area percent required for motion")
    parser.add_argument("--min-duration", type=float, default=1.5)
    parser.add_argument("--merge-gap", type=float, default=8.0)
    parser.add_argument("--pre-buffer", type=float, default=5.0)
    parser.add_argument("--post-buffer", type=float, default=8.0)
    parser.add_argument("--scan-only", action="store_true")
    args = parser.parse_args()

    start_utc = parse_camera_time(args.start).astimezone(timezone.utc)
    end_utc = parse_camera_time(args.end).astimezone(timezone.utc)
    args.out_dir.mkdir(parents=True, exist_ok=True)

    rtsp_url = (
        f"rtsp://{args.user}:{args.password}@{args.camera}/Streaming/tracks/{args.track}/"
        f"?starttime={utc_tag(start_utc)}&endtime={utc_tag(end_utc)}"
    )

    intervals = scan_rtsp_motion(
        rtsp_url=rtsp_url,
        start_utc=start_utc,
        end_utc=end_utc,
        sample_fps=args.sample_fps,
        resize_width=args.resize_width,
        threshold=args.threshold,
        min_area_percent=args.min_area,
        min_duration=args.min_duration,
        merge_gap=args.merge_gap,
        pre_buffer=args.pre_buffer,
        post_buffer=args.post_buffer,
    )

    interval_csv = args.out_dir / "motion_intervals.csv"
    write_intervals(interval_csv, intervals)
    print(f"Wrote {len(intervals)} merged motion interval(s) to {interval_csv}")

    if args.scan_only:
        return 0

    for index, interval in enumerate(intervals, start=1):
        out_file = args.out_dir / f"{index:04d}_{utc_tag(interval.start)}-{utc_tag(interval.end)}.mp4"
        print(f"Downloading motion {index}/{len(intervals)}: {out_file}")
        download_interval(args.camera, args.user, args.password, args.track, interval, out_file)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
