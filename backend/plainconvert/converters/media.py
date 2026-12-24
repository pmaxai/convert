"""Audio and video conversion with FFmpeg."""

import json
from pathlib import Path

from ..config import settings
from .common import DAMAGED, Context, ConvertError

# Playlist-like formats (HLS, DASH, concat) are left out on purpose: they can point at other files.
DEMUXERS = ",".join(
    ("mov", "mp4", "matroska", "webm", "avi", "asf", "flv", "mpeg", "mpegts", "mpegvideo", "gif",
     "mp3", "aac", "ogg", "flac", "wav", "w64", "aiff", "amr", "amrnb", "amrwb", "caf")
)  # fmt: skip
SAFE_INPUT = ("-protocol_whitelist", "file", "-format_whitelist", DEMUXERS)

AUDIO = {
    "mp3": ("libmp3lame", "mp3"), "m4a": ("aac", "ipod"), "aac": ("aac", "adts"),
    "ogg": ("libvorbis", "ogg"), "opus": ("libopus", "opus"), "flac": ("flac", "flac"),
    "wav": ("pcm_s16le", "wav"),
}  # fmt: skip
VIDEO = {"mp4": "mp4", "mov": "mov", "mkv": "matroska", "webm": "webm"}
COPYABLE = {
    "mp4": ({"h264", "hevc", "av1", "mpeg4", "vp9"}, {"aac", "mp3", "ac3", "opus", "flac"}),
    "mov": ({"h264", "hevc", "mpeg4", "prores", "mjpeg"}, {"aac", "mp3", "ac3", "pcm_s16le", "alac"}),
    "webm": ({"vp8", "vp9", "av1"}, {"opus", "vorbis"}),
}


class Source:
    def __init__(self, ctx: Context, path: Path):
        out = ctx.run("ffprobe", "-v", "error", *SAFE_INPUT, "-of", "json", "-show_format", "-show_streams", path)
        info = json.loads(out)
        streams = info.get("streams", [])
        self.video = next(
            (s for s in streams if s.get("codec_type") == "video"
             and not s.get("disposition", {}).get("attached_pic")), None,
        )  # fmt: skip
        self.audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
        candidates = [info.get("format", {}).get("duration"), *(s.get("duration") for s in streams)]
        self.duration = next((float(d) for d in candidates if d not in (None, "N/A")), 0.0)


def _trim(source: Source, o: dict) -> tuple[list[str], float]:
    """Seek arguments for before the input, and the resulting length (0 if unknown)."""
    start, end = o["start"] or 0, o["end"]
    if end is not None and end <= start:
        raise ConvertError("The end has to be after the start.")
    if source.duration and start >= source.duration:
        raise ConvertError(f"The start is after the end of the file ({source.duration:.0f} seconds).")
    args = ["-ss", f"{start:.3f}"] if start else []
    if end is not None:
        args += ["-t", f"{end - start:.3f}"]
    if source.duration:
        length = min(end if end is not None else source.duration, source.duration) - start
    else:
        length = end - start if end is not None else 0
    return args, length


def _ffmpeg(ctx: Context, before: list, after: list, target: Path | str, length: float,
            span: tuple[float, float] = (0, 1), message: str = DAMAGED) -> None:  # fmt: skip
    def on_line(line: str) -> None:
        key, _, value = line.strip().partition("=")
        if key == "out_time_us" and value.lstrip("-").isdigit() and length:
            done = min(1.0, max(0, int(value)) / 1e6 / length)
            ctx.progress(span[0] + done * (span[1] - span[0]))

    ctx.run(
        "ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-y", "-progress", "pipe:1", "-nostats",
        *SAFE_INPUT, "-threads", "2", *before, "-i", ctx.input, "-sn", "-dn", "-threads", "2",
        *after, target, on_line=on_line, message=message,
    )  # fmt: skip


def audio(ctx: Context) -> None:
    o, fmt = ctx.opts, ctx.output
    source = Source(ctx, ctx.input)
    if not source.audio:
        raise ConvertError("This file has no sound.")
    seek, length = _trim(source, o)
    codec, muxer = AUDIO[fmt]
    args = ["-map", "0:a:0", "-vn", "-c:a", codec]

    rate = int(o["sample_rate"]) if o["sample_rate"] != "keep" else int(source.audio.get("sample_rate") or 44100)
    if fmt == "opus":
        rate = next((r for r in (16000, 24000, 48000) if r >= rate), 48000)
    elif fmt in ("mp3", "aac", "m4a", "ogg"):
        rate = min(rate, 48000)
    args += ["-ar", str(rate)]
    # Compressed formats are limited to stereo; surround sound is mixed down.
    channels = int(o["channels"]) if o["channels"] != "keep" else int(source.audio.get("channels") or 2)
    if fmt not in ("flac", "wav"):
        channels = min(channels, 2)
    args += ["-ac", str(channels)]
    if fmt == "ogg" and (rate < 40000 or channels == 1):
        args += ["-q:a", "5"]  # Vorbis refuses high bitrates here, so let it choose by quality
    elif fmt == "opus":
        args += ["-b:a", f"{min(int(o['bitrate']), 256 * channels)}k"]
    elif fmt not in ("flac", "wav"):
        args += ["-b:a", f"{o['bitrate']}k"]
    if o["normalize"]:
        args += ["-af", "loudnorm=I=-16:TP=-1.5:LRA=11"]
    args += ["-map_metadata", "-1"] if o["strip"] else []
    _ffmpeg(ctx, seek, [*args, "-f", muxer], ctx.result(), length)


def video(ctx: Context) -> None:
    source = Source(ctx, ctx.input)
    if not source.video:
        raise ConvertError("This file has no picture. Choose an audio format instead.")
    seek, length = _trim(source, ctx.opts)
    if ctx.output == "gif":
        _gif(ctx, seek, length)
    elif ctx.opts["mode"] == "copy":
        _copy(ctx, source, seek, length)
    else:
        _encode(ctx, source, seek, length)


def _gif(ctx: Context, seek: list, length: float) -> None:
    o = ctx.opts
    if length > 60:
        raise ConvertError("GIFs can be at most 60 seconds long. Use the start and end options to cut.")
    # Bayer dithering keeps files much smaller than the default.
    graph = (
        f"fps={o['gif_fps']},scale='min({o['gif_width']},iw)':-2:flags=lanczos,split[a][b];"
        "[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4"
    )
    _ffmpeg(ctx, [*seek, *([] if ctx.opts["end"] else ["-t", "61"])],
            ["-an", "-filter_complex", graph, "-loop", "0", "-f", "gif"], ctx.result(), length)  # fmt: skip


def _copy(ctx: Context, source: Source, seek: list, length: float) -> None:
    fmt, mute = ctx.output, ctx.opts["mute"]
    video_ok, audio_ok = COPYABLE.get(fmt, (None, None))
    codecs = [(source.video["codec_name"], video_ok)]
    if source.audio and not mute:
        codecs.append((source.audio["codec_name"], audio_ok))
    for name, allowed in codecs:
        if allowed is not None and name not in allowed:
            raise ConvertError(f"{fmt.upper()} cannot hold {name.upper()} streams. Choose a quality instead.")
    args = ["-map", "0:v:0", *(["-an"] if mute else ["-map", "0:a:0?"]), "-c", "copy"]
    if fmt in ("mp4", "mov"):
        args += ["-movflags", "+faststart"]
    _ffmpeg(ctx, seek, [*args, "-f", VIDEO[fmt]], ctx.result(), length)


def _encode(ctx: Context, source: Source, seek: list, length: float) -> None:
    o, fmt = ctx.opts, ctx.output
    limit = settings.max_video_height
    if o["resolution"] != "keep":
        limit = min(limit, int(o["resolution"]))
    # "1080p" is the short side, so that portrait videos are not shrunk further than landscape ones.
    side = lambda s: f"trunc(min({limit},{s})/2)*2"  # noqa: E731
    filters = [f"scale=w='if(gt(iw,ih),-2,{side('iw')})':h='if(gt(iw,ih),{side('ih')},-2)'"]
    if o["fps"] != "keep":
        filters.insert(0, f"fps={o['fps']}")
    filters.append("format=yuv420p")

    has_audio = bool(source.audio) and not o["mute"]
    webm = fmt == "webm"
    common = ["-map", "0:v:0", "-vf", ",".join(filters)]
    if webm:
        common += ["-c:v", "libvpx-vp9", "-deadline", "good", "-cpu-used", "5", "-row-mt", "1"]
    else:
        common += ["-c:v", "libx264", "-preset", "veryfast"]
    sound = ["-an"]
    if has_audio:
        sound = ["-map", "0:a:0", "-c:a", "libopus" if webm else "aac", "-ac", "2"]
    end = ["-f", VIDEO[fmt], *(["-movflags", "+faststart"] if fmt in ("mp4", "mov") else [])]
    target = ctx.result()

    if o["mode"] == "quality":
        crf = {"high": (19, 28), "balanced": (23, 34), "small": (28, 41)}[o["quality"]][webm]
        rate = ["-crf", str(crf), *(["-b:v", "0"] if webm else [])]
        _ffmpeg(ctx, seek, [*common, *rate, *sound, *(["-b:a", "128k"] if has_audio else []), *end], target, length)
        return

    if not length:
        raise ConvertError("The length of this video is unknown, so a maximum size cannot be planned.")
    limit_bytes = o["target_mb"] * 1_000_000
    total = limit_bytes * 8 / length * 0.96  # leaves room for the container
    sound_rate = min(128_000, max(32_000, total * 0.12)) if has_audio else 0
    log = ctx.tmp / "pass"
    factor = 1.0
    for attempt in range(2):
        rate = int((total - sound_rate) * factor)
        if rate < 40_000:
            least = (40_000 + sound_rate) * length / 8 / 0.96 / 1_000_000
            raise ConvertError(f"This maximum size is too small. This video needs about {least:.1f} MB or more.")
        # Bursts are capped, or short clips would overshoot.
        video_rate = ["-b:v", str(rate), "-maxrate", str(int(rate * 1.5)), "-bufsize", str(rate * 2)]
        base, passes = attempt * 0.5, [*common, *video_rate, "-passlogfile", log]
        _ffmpeg(ctx, seek, [*passes, "-pass", "1", "-an", "-f", "null"], "-", length, (base, base + 0.2))
        audio_rate = ["-b:a", str(int(sound_rate))] if has_audio else []
        _ffmpeg(ctx, seek, [*passes, "-pass", "2", *sound, *audio_rate, *end], target, length, (base + 0.2, base + 0.5))
        size = target.stat().st_size
        if size <= limit_bytes:
            return
        factor = limit_bytes / size * 0.95
    if size > limit_bytes:
        raise ConvertError(f"The smallest result was {size / 1e6:.1f} MB. Try a lower resolution or frame rate.")
