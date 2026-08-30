import argparse
import csv
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cv2


NAME_TIME_RE = re.compile(
    r"^\d+_(?P<date>\d{8})_(?P<start>\d{6})Z-(?P<end>\d{6})Z\.(?:mp4|avi|mov|mkv)$",
    re.IGNORECASE,
)


@dataclass
class MotionInterval:
    file: Path
    start_seconds: float
    end_seconds: float
    max_motion_ratio: float
    snapshot: str = ""

    def absolute_start(self) -> datetime | None:
        base = clip_start_from_name(self.file)
        return None if base is None else base + timedelta(seconds=self.start_seconds)

    def absolute_end(self) -> datetime | None:
        base = clip_start_from_name(self.file)
        return None if base is None else base + timedelta(seconds=self.end_seconds)


def clip_start_from_name(path: Path) -> datetime | None:
    match = NAME_TIME_RE.match(path.name)
    if not match:
        return None

    return datetime.strptime(
        match.group("date") + match.group("start"), "%Y%m%d%H%M%S"
    ).replace(tzinfo=timezone.utc)


def iter_movies(path: Path) -> list[Path]:
    if path.is_file():
        return [path]

    exts = {".mp4", ".avi", ".mov", ".mkv"}
    return sorted(p for p in path.rglob("*") if p.suffix.lower() in exts)


def merge_intervals(intervals: list[MotionInterval], merge_gap: float) -> list[MotionInterval]:
    if not intervals:
        return []

    merged = [intervals[0]]
    for current in intervals[1:]:
        previous = merged[-1]
        if current.file == previous.file and current.start_seconds <= previous.end_seconds + merge_gap:
            previous.end_seconds = max(previous.end_seconds, current.end_seconds)
            previous.max_motion_ratio = max(previous.max_motion_ratio, current.max_motion_ratio)
            if not previous.snapshot:
                previous.snapshot = current.snapshot
        else:
            merged.append(current)
    return merged


def detect_in_movie(
    movie: Path,
    sample_fps: float,
    threshold: int,
    min_area_ratio: float,
    min_duration: float,
    merge_gap: float,
    pre_buffer: float,
    post_buffer: float,
    snapshots_dir: Path | None,
) -> list[MotionInterval]:
    cap = cv2.VideoCapture(str(movie))
    if not cap.isOpened():
        print(f"WARNING: cannot open {movie}")
        return []

    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    frame_count = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
    duration = frame_count / fps if fps else 0
    step_frames = max(1, int(round(fps / sample_fps)))
    min_area_ratio = min_area_ratio / 100.0

    previous = None
    intervals: list[MotionInterval] = []
    active: MotionInterval | None = None
    frame_index = 0

    while True:
        ok, frame = cap.read()
        if not ok:
            break

        if frame_index % step_frames:
            frame_index += 1
            continue

        timestamp = frame_index / fps
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        gray = cv2.GaussianBlur(gray, (21, 21), 0)

        if previous is None:
            previous = gray
            frame_index += 1
            continue

        diff = cv2.absdiff(previous, gray)
        _, mask = cv2.threshold(diff, threshold, 255, cv2.THRESH_BINARY)
        mask = cv2.dilate(mask, None, iterations=2)
        motion_ratio = cv2.countNonZero(mask) / mask.size
        has_motion = motion_ratio >= min_area_ratio

        if has_motion and active is None:
            snapshot = ""
            if snapshots_dir:
                snapshots_dir.mkdir(parents=True, exist_ok=True)
                snapshot_path = snapshots_dir / f"{movie.stem}_{int(timestamp):06d}.jpg"
                cv2.imwrite(str(snapshot_path), frame)
                snapshot = str(snapshot_path)

            active = MotionInterval(
                file=movie,
                start_seconds=max(0.0, timestamp - pre_buffer),
                end_seconds=min(duration, timestamp + post_buffer),
                max_motion_ratio=motion_ratio,
                snapshot=snapshot,
            )
        elif has_motion and active is not None:
            active.end_seconds = min(duration, timestamp + post_buffer)
            active.max_motion_ratio = max(active.max_motion_ratio, motion_ratio)
        elif not has_motion and active is not None:
            if active.end_seconds - active.start_seconds >= min_duration:
                intervals.append(active)
            active = None

        previous = gray
        frame_index += 1

    if active is not None and active.end_seconds - active.start_seconds >= min_duration:
        intervals.append(active)

    cap.release()
    return merge_intervals(intervals, merge_gap)


def write_csv(path: Path, intervals: list[MotionInterval]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "file",
                "start_seconds",
                "end_seconds",
                "start_utc",
                "end_utc",
                "max_motion_percent",
                "snapshot",
            ],
        )
        writer.writeheader()
        for interval in intervals:
            start_utc = interval.absolute_start()
            end_utc = interval.absolute_end()
            writer.writerow(
                {
                    "file": str(interval.file),
                    "start_seconds": f"{interval.start_seconds:.2f}",
                    "end_seconds": f"{interval.end_seconds:.2f}",
                    "start_utc": start_utc.isoformat() if start_utc else "",
                    "end_utc": end_utc.isoformat() if end_utc else "",
                    "max_motion_percent": f"{interval.max_motion_ratio * 100:.4f}",
                    "snapshot": interval.snapshot,
                }
            )


def main() -> int:
    parser = argparse.ArgumentParser(description="Detect movement intervals in camera movie files.")
    parser.add_argument("input", type=Path, help="Movie file or folder of movies to scan")
    parser.add_argument("--output", type=Path, default=Path("motion_intervals.csv"))
    parser.add_argument("--snapshots", type=Path, default=None, help="Optional folder for motion snapshots")
    parser.add_argument("--sample-fps", type=float, default=2.0, help="Frames per second to inspect")
    parser.add_argument("--threshold", type=int, default=25, help="Pixel-difference threshold")
    parser.add_argument("--min-area", type=float, default=0.25, help="Minimum changed frame area, percent")
    parser.add_argument("--min-duration", type=float, default=1.5, help="Ignore shorter motion bursts, seconds")
    parser.add_argument("--merge-gap", type=float, default=5.0, help="Merge detections separated by this many seconds")
    parser.add_argument("--pre-buffer", type=float, default=3.0, help="Seconds to include before motion")
    parser.add_argument("--post-buffer", type=float, default=5.0, help="Seconds to include after motion")
    args = parser.parse_args()

    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.snapshots:
        args.snapshots.mkdir(parents=True, exist_ok=True)

    movies = iter_movies(args.input)
    print(f"Scanning {len(movies)} movie(s)")

    intervals: list[MotionInterval] = []
    for index, movie in enumerate(movies, start=1):
        print(f"[{index}/{len(movies)}] {movie}")
        intervals.extend(
            detect_in_movie(
                movie=movie,
                sample_fps=args.sample_fps,
                threshold=args.threshold,
                min_area_ratio=args.min_area,
                min_duration=args.min_duration,
                merge_gap=args.merge_gap,
                pre_buffer=args.pre_buffer,
                post_buffer=args.post_buffer,
                snapshots_dir=args.snapshots,
            )
        )

    write_csv(args.output, intervals)
    total_seconds = sum(i.end_seconds - i.start_seconds for i in intervals)
    print(f"Wrote {len(intervals)} interval(s) to {args.output}")
    print(f"Motion duration: {total_seconds / 60:.1f} minutes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
