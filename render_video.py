#!/usr/bin/env python3
"""render_video.py — Render a timestamped terminal log into a 1280x720 MP4 video.

Input format:
  UTF-8 text file where each line is prefixed with elapsed seconds and a pipe:
      0.00|======================================================================
      0.50|  ACT 0: OpenShell Status & Baseline Policy Summary
     12.30|$ openshell status

  Tip — capture a timestamped log from ./demo.sh:
      ./demo.sh 2>&1 | python3 -u -c '
      import sys, time
      t0 = time.monotonic()
      for line in sys.stdin:
          sys.stdout.write(f"{time.monotonic() - t0:.2f}|{line}")
          sys.stdout.flush()
      ' > demo.log

Usage:
  python3 render_video.py demo.log -o clawgate-demo.mp4
  python3 render_video.py demo.log -o clawgate-demo.mp4 --speed 1.5 --max-duration 120

Dependencies:
  Python 3.9+, Pillow (PIL), and ffmpeg in PATH.
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Iterable

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError as exc:
    sys.stderr.write(
        "error: Pillow is required (pip install pillow)\n"
        f"details: {exc}\n"
    )
    raise SystemExit(1)

WIDTH = 1280
HEIGHT = 720
TITLE_BAR_HEIGHT = 44
PAD_X = 24
PAD_TOP = 14
PAD_BOTTOM = 16
PROGRESS_BAR_HEIGHT = 3

DEFAULT_TITLE = "ClawGate — Approval-Gated Agent (OpenClaw + NVIDIA OpenShell)"
DEFAULT_MAX_LINES = 28
DEFAULT_FPS = 24
DEFAULT_FONT_SIZE = 15
DEFAULT_TAIL_SECS = 3.0
DEFAULT_MAX_DURATION = 180.0

# Dark GitHub-like terminal color palette
BG_COLOR = (13, 17, 23)            # #0d1117
TITLE_BG_COLOR = (22, 27, 34)      # #161b22
BORDER_COLOR = (48, 54, 61)        # #30363d
TITLE_TEXT_COLOR = (201, 209, 217) # #c9d1d9
MUTED_COLOR = (139, 148, 158)      # #8b949e
PROGRESS_BG = (33, 38, 45)         # #21262d
PROGRESS_FG = (88, 166, 255)       # #58a6ff

DOT_RED = (255, 95, 86)
DOT_YELLOW = (255, 189, 46)
DOT_GREEN = (39, 201, 63)

# Semantic terminal line colors
COLOR_DEFAULT = (230, 237, 243)    # #e6edf3
COLOR_BANNER = (121, 192, 255)     # #79c0ff
COLOR_STEP = (210, 168, 255)       # #d2a8ff
COLOR_CMD = (126, 231, 135)        # #7ee787
COLOR_OK = (63, 185, 80)           # #3fb950
COLOR_WARN = (210, 153, 34)        # #d29922
COLOR_ERR = (248, 81, 73)          # #f85149
COLOR_CURSOR = (88, 166, 255)      # #58a6ff

TIMESTAMP_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\|(.*)$")
ANSI_RE = re.compile(
    r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])"
)

CANDIDATE_FONTS = [
    # Linux (Debian / Ubuntu / Fedora / Arch)
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
    "/usr/share/fonts/truetype/ubuntu/UbuntuMono-R.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansMono-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansMono-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeMono.ttf",
    "/usr/share/fonts/TTF/DejaVuSansMono.ttf",
    # macOS
    "/System/Library/Fonts/Menlo.ttc",
    "/System/Library/Fonts/Monaco.ttf",
    "/System/Library/Fonts/SFNSMono.ttf",
    "/System/Library/Fonts/Courier.ttc",
    "/Library/Fonts/Courier New.ttf",
]


def strip_ansi(text: str) -> str:
    text = ANSI_RE.sub("", text)
    text = text.replace("\r", "").replace("\t", "    ")
    # Strip remaining non-printable ASCII control chars
    return "".join(ch for ch in text if ch >= " " or ch == "\n")


def load_font(
    font_path: str | None, size: int
) -> tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, bool]:
    """Load a monospace TrueType font, returning (font, is_truetype)."""
    candidates: list[str] = []
    if font_path:
        candidates.append(font_path)
    candidates.extend(CANDIDATE_FONTS)

    for path in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size), True
            except OSError:
                continue

    # Pillow >= 10.1 supports sized default font
    try:
        return ImageFont.load_default(size=size), True
    except TypeError:
        return ImageFont.load_default(), False


def measure_text(
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont, text: str
) -> tuple[float, float]:
    if hasattr(font, "getbbox"):
        bbox = font.getbbox(text or "M")
        return float(bbox[2] - bbox[0]), float(bbox[3] - bbox[1])
    w, h = font.getsize(text or "M")  # type: ignore[attr-defined]
    return float(w), float(h)


def classify_line_color(line: str) -> tuple[int, int, int]:
    stripped = line.strip()
    if not stripped:
        return COLOR_DEFAULT
    if (
        stripped.startswith("====")
        or stripped.startswith("ACT ")
        or stripped.startswith("CLAWGATE DEMO")
        or stripped.startswith("DEMO COMPLETE")
    ):
        return COLOR_BANNER
    if stripped.startswith(">>> "):
        return COLOR_STEP
    if stripped.startswith("$ "):
        return COLOR_CMD
    if (
        stripped.startswith("[VERIFIED]")
        or stripped.startswith("[OK]")
        or stripped.startswith("APPROVED:")
        or stripped.startswith("[APPROVED")
    ):
        return COLOR_OK
    if (
        stripped.startswith("[FAIL]")
        or stripped.startswith("DENIED:")
        or stripped.startswith("[DENIED")
        or stripped.startswith("curl:")
        or "response 403" in stripped.lower()
        or "403 forbidden" in stripped.lower()
        or "permission denied" in stripped.lower()
    ):
        return COLOR_ERR
    if (
        stripped.startswith("[PENDING")
        or '"status":"pending"' in stripped
        or stripped.startswith("Review the generated policy")
    ):
        return COLOR_WARN
    return COLOR_DEFAULT


def parse_log(path: Path) -> list[tuple[float, str]]:
    """Parse timestamped log lines (`<seconds>|<text>`)."""
    events: list[tuple[float, str]] = []
    last_ts = 0.0

    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for raw_line in fh:
            line = raw_line.rstrip("\r\n")
            match = TIMESTAMP_RE.match(line)
            if match:
                ts = max(last_ts, float(match.group(1)))
                text = strip_ansi(match.group(2))
                last_ts = ts
            else:
                ts = last_ts
                text = strip_ansi(line)
            events.append((ts, text))

    return events


def retime_events(
    events: list[tuple[float, str]],
    *,
    speed: float,
    max_gap: float | None,
    max_duration: float,
    tail: float,
    truncate: bool,
) -> tuple[list[tuple[float, str]], float]:
    """Apply speed factor, optional gap compression, and total duration cap."""
    if not events:
        return [], max(1.0, tail)

    # 1. Scale by speed factor
    scaled: list[tuple[float, str]] = [(ts / speed, text) for ts, text in events]

    # 2. Optional idle gap compression (useful when LLM responses take 15-30s)
    if max_gap is not None and max_gap > 0:
        compressed: list[tuple[float, str]] = []
        out_t = scaled[0][0]
        prev_in_t = scaled[0][0]
        compressed.append((out_t, scaled[0][1]))
        for in_t, text in scaled[1:]:
            dt = max(0.0, in_t - prev_in_t)
            out_t += min(dt, max_gap)
            compressed.append((out_t, text))
            prev_in_t = in_t
        scaled = compressed

    # 3. Enforce max_duration cap if enabled (> 0)
    last_ts = scaled[-1][0]
    total_duration = last_ts + tail

    if max_duration > 0 and total_duration > max_duration:
        effective_tail = min(tail, max_duration * 0.15)
        budget = max(0.5, max_duration - effective_tail)
        if truncate:
            scaled = [(t, txt) for t, txt in scaled if t <= budget]
            total_duration = max_duration
        else:
            factor = budget / last_ts if last_ts > 0 else 1.0
            scaled = [(t * factor, txt) for t, txt in scaled]
            total_duration = min(max_duration, scaled[-1][0] + effective_tail)

    return scaled, max(total_duration, 1.0)


def wrap_line(text: str, cols: int) -> list[str]:
    if not text:
        return [""]
    out: list[str] = []
    idx = 0
    n = len(text)
    while idx < n:
        out.append(text[idx : idx + cols])
        idx += cols
    return out


def expand_wrapped_events(
    events: Iterable[tuple[float, str]], cols: int
) -> list[tuple[float, str, tuple[int, int, int]]]:
    expanded: list[tuple[float, str, tuple[int, int, int]]] = []
    for ts, text in events:
        color = classify_line_color(text)
        for chunk in wrap_line(text, cols):
            expanded.append((ts, chunk, color))
    return expanded


def format_mmss(seconds: float) -> str:
    whole = max(0, int(seconds))
    return f"{whole // 60:02d}:{whole % 60:02d}"


def build_base_frame(
    title: str,
    title_font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    is_truetype: bool,
) -> Image.Image:
    img = Image.new("RGB", (WIDTH, HEIGHT), BG_COLOR)
    draw = ImageDraw.Draw(img)

    # Title bar background & bottom divider
    draw.rectangle([0, 0, WIDTH, TITLE_BAR_HEIGHT], fill=TITLE_BG_COLOR)
    draw.line(
        [(0, TITLE_BAR_HEIGHT), (WIDTH, TITLE_BAR_HEIGHT)],
        fill=BORDER_COLOR,
        width=1,
    )

    # Window control dots
    dot_y = TITLE_BAR_HEIGHT // 2
    dot_r = 6
    for idx, color in enumerate((DOT_RED, DOT_YELLOW, DOT_GREEN)):
        cx = 22 + idx * 20
        draw.ellipse(
            [cx - dot_r, dot_y - dot_r, cx + dot_r, dot_y + dot_r],
            fill=color,
        )

    safe_title = title if is_truetype else title.replace("—", "--")
    tw, th = measure_text(title_font, safe_title)
    tx = max(90.0, (WIDTH - tw) / 2.0)
    ty = (TITLE_BAR_HEIGHT - th) / 2.0 - 1
    draw.text((tx, ty), safe_title, fill=TITLE_TEXT_COLOR, font=title_font)

    return img


def render_frame(
    base_img: Image.Image,
    visible_lines: list[tuple[str, tuple[int, int, int]]],
    *,
    body_font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    timer_font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    line_height: int,
    char_width: float,
    elapsed_secs: float,
    total_secs: float,
    cursor_on: bool,
) -> bytes:
    img = base_img.copy()
    draw = ImageDraw.Draw(img)

    # Right-aligned elapsed / total timer in title bar
    timer_text = f"{format_mmss(elapsed_secs)} / {format_mmss(total_secs)}"
    tw, th = measure_text(timer_font, timer_text)
    draw.text(
        (WIDTH - PAD_X - tw, (TITLE_BAR_HEIGHT - th) / 2.0 - 1),
        timer_text,
        fill=MUTED_COLOR,
        font=timer_font,
    )

    # Terminal text lines
    y = TITLE_BAR_HEIGHT + PAD_TOP
    last_line_text = ""
    for text, color in visible_lines:
        if text:
            draw.text((PAD_X, y), text, fill=color, font=body_font)
        last_line_text = text
        y += line_height

    # Subtle blinking block cursor after latest line
    if cursor_on:
        if visible_lines:
            cursor_y = TITLE_BAR_HEIGHT + PAD_TOP + (len(visible_lines) - 1) * line_height
            cursor_x = PAD_X + int(len(last_line_text) * char_width) + 2
            if cursor_x + 9 > WIDTH - PAD_X:
                cursor_x = PAD_X
                cursor_y += line_height
        else:
            cursor_x = PAD_X
            cursor_y = TITLE_BAR_HEIGHT + PAD_TOP

        if cursor_y + line_height <= HEIGHT - PROGRESS_BAR_HEIGHT - 2:
            draw.rectangle(
                [cursor_x, cursor_y + 2, cursor_x + 8, cursor_y + line_height - 4],
                fill=COLOR_CURSOR,
            )

    # Bottom progress bar
    bar_y0 = HEIGHT - PROGRESS_BAR_HEIGHT
    draw.rectangle([0, bar_y0, WIDTH, HEIGHT], fill=PROGRESS_BG)
    progress = min(1.0, max(0.0, elapsed_secs / total_secs)) if total_secs > 0 else 1.0
    fill_w = int(WIDTH * progress)
    if fill_w > 0:
        draw.rectangle([0, bar_y0, fill_w, HEIGHT], fill=PROGRESS_FG)

    return img.tobytes()


def render_video(
    input_path: Path,
    output_path: Path,
    *,
    speed: float,
    max_duration: float,
    max_gap: float | None,
    truncate: bool,
    fps: int,
    tail: float,
    max_lines: int,
    font_path: str | None,
    font_size: int,
    title: str,
    crf: int,
) -> None:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise RuntimeError("ffmpeg binary not found in PATH")

    raw_events = parse_log(input_path)
    if not raw_events:
        raise RuntimeError(f"input log file is empty: {input_path}")

    events, total_duration = retime_events(
        raw_events,
        speed=speed,
        max_gap=max_gap,
        max_duration=max_duration,
        tail=tail,
        truncate=truncate,
    )

    body_font, is_truetype = load_font(font_path, font_size)
    title_font, _ = load_font(font_path, max(13, font_size))
    timer_font, _ = load_font(font_path, max(12, font_size - 1))

    char_w, _ = measure_text(body_font, "M")
    if char_w <= 0:
        char_w = float(font_size) * 0.6

    usable_width = WIDTH - 2 * PAD_X
    cols = max(40, int(usable_width // char_w))

    usable_height = HEIGHT - TITLE_BAR_HEIGHT - PAD_TOP - PAD_BOTTOM - PROGRESS_BAR_HEIGHT
    line_height = max(14, usable_height // max_lines)

    wrapped_events = expand_wrapped_events(events, cols)
    base_img = build_base_frame(title, title_font, is_truetype)

    total_frames = max(1, int(math.ceil(total_duration * fps)))
    output_path.parent.mkdir(parents=True, exist_ok=True)

    ffmpeg_cmd = [
        ffmpeg_bin,
        "-y",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-vcodec",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{WIDTH}x{HEIGHT}",
        "-r",
        str(fps),
        "-i",
        "-",
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        str(crf),
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(output_path),
    ]

    proc = subprocess.Popen(
        ffmpeg_cmd,
        stdin=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdin is not None

    event_idx = 0
    num_events = len(wrapped_events)
    history: list[tuple[str, tuple[int, int, int]]] = []

    last_cache_key: tuple[int, int, bool, int] | None = None
    cached_frame: bytes = b""
    unique_renders = 0

    try:
        for frame_num in range(total_frames):
            t = frame_num / fps
            while event_idx < num_events and wrapped_events[event_idx][0] <= t:
                _, text, color = wrapped_events[event_idx]
                history.append((text, color))
                event_idx += 1

            elapsed_sec_int = int(t)
            cursor_on = (int(t * 2) % 2) == 0
            progress_bucket = int((t / total_duration) * WIDTH) if total_duration > 0 else WIDTH
            # Cache key avoids redundant Pillow redraws when display state is identical
            cache_key = (event_idx, elapsed_sec_int, cursor_on, progress_bucket // 4)

            if cache_key != last_cache_key:
                visible = history[-max_lines:]
                cached_frame = render_frame(
                    base_img,
                    visible,
                    body_font=body_font,
                    timer_font=timer_font,
                    line_height=line_height,
                    char_width=char_w,
                    elapsed_secs=t,
                    total_secs=total_duration,
                    cursor_on=cursor_on,
                )
                last_cache_key = cache_key
                unique_renders += 1

            proc.stdin.write(cached_frame)
    except BrokenPipeError:
        pass
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass

    proc.wait()
    stderr_bytes = proc.stderr.read() if proc.stderr else b""
    if proc.returncode != 0:
        err_msg = stderr_bytes.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"ffmpeg exited with code {proc.returncode}: {err_msg}")

    print(
        f"Rendered {output_path} ({WIDTH}x{HEIGHT}, {total_duration:.1f}s @ {fps}fps, "
        f"{total_frames} frames, {unique_renders} unique redraws, {len(wrapped_events)} lines)"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Render a timestamped terminal log (`seconds|text`) into a 1280x720 MP4 video.",
    )
    parser.add_argument(
        "input",
        type=Path,
        help="Path to timestamped log file (lines formatted as `<seconds>|<text>`)",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Output MP4 path (default: <input_stem>.mp4)",
    )
    parser.add_argument(
        "--speed",
        type=float,
        default=1.0,
        help="Playback speed factor (>1.0 is faster; default: 1.0)",
    )
    parser.add_argument(
        "--max-duration",
        type=float,
        default=DEFAULT_MAX_DURATION,
        help=f"Cap total video duration in seconds (0 = unlimited; default: {DEFAULT_MAX_DURATION})",
    )
    parser.add_argument(
        "--max-gap",
        type=float,
        default=None,
        help="Optional max idle gap in seconds between consecutive log lines (e.g., 4.0)",
    )
    parser.add_argument(
        "--truncate",
        action="store_true",
        help="When --max-duration is exceeded, truncate tail instead of uniformly scaling timestamps",
    )
    parser.add_argument(
        "--fps",
        type=int,
        default=DEFAULT_FPS,
        help=f"Output frames per second (default: {DEFAULT_FPS})",
    )
    parser.add_argument(
        "--tail",
        type=float,
        default=DEFAULT_TAIL_SECS,
        help=f"Seconds to hold the final frame at the end (default: {DEFAULT_TAIL_SECS})",
    )
    parser.add_argument(
        "--max-lines",
        type=int,
        default=DEFAULT_MAX_LINES,
        help=f"Number of visible terminal lines to keep while auto-scrolling (default: {DEFAULT_MAX_LINES})",
    )
    parser.add_argument(
        "--font",
        default=None,
        help="Optional path to a monospace .ttf/.ttc/.otf font file",
    )
    parser.add_argument(
        "--font-size",
        type=int,
        default=DEFAULT_FONT_SIZE,
        help=f"Terminal font size in pixels (default: {DEFAULT_FONT_SIZE})",
    )
    parser.add_argument(
        "--title",
        default=DEFAULT_TITLE,
        help=f"Window title bar text (default: {DEFAULT_TITLE!r})",
    )
    parser.add_argument(
        "--crf",
        type=int,
        default=20,
        help="H.264 CRF quality (lower = higher quality; default: 20)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.input.is_file():
        parser.error(f"input file not found: {args.input}")
    if args.speed <= 0:
        parser.error("--speed must be > 0")
    if args.fps <= 0 or args.fps > 60:
        parser.error("--fps must be between 1 and 60")
    if args.max_lines < 5:
        parser.error("--max-lines must be >= 5")
    if args.tail < 0:
        parser.error("--tail must be >= 0")

    output_path = args.output if args.output else args.input.with_suffix(".mp4")

    try:
        render_video(
            args.input,
            output_path,
            speed=args.speed,
            max_duration=args.max_duration,
            max_gap=args.max_gap,
            truncate=args.truncate,
            fps=args.fps,
            tail=args.tail,
            max_lines=args.max_lines,
            font_path=args.font,
            font_size=args.font_size,
            title=args.title,
            crf=args.crf,
        )
    except Exception as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
