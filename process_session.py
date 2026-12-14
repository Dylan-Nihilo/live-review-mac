"""Create a local evidence archive from a recording or a group of screenshots."""
import argparse
import json
import math
import shutil
import subprocess
import time
from difflib import SequenceMatcher
from fractions import Fraction
from pathlib import Path

from review_files import new_directory

KEEP_SCORE = 0.8
IMAGES = {".jpg", ".jpeg", ".png", ".webp"}


def new_lines(lines, seen, threshold=0.6):
    """Fuzzy highlights only. The archive retains individual OCR lines as evidence."""
    return [line for line in lines if len(line) >= 2 and line not in seen
            and not any(SequenceMatcher(None, line, old).ratio() >= threshold for old in seen)]


def video_info(path):
    if not shutil.which("ffprobe"):
        from imageio_ffmpeg import read_frames as inspect_frames
        stream = inspect_frames(str(path))
        try:
            meta = next(stream)
            return float(meta["duration"]), bool(meta.get("audio_codec"))
        finally:
            stream.close()
    run = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "format=duration:stream=codec_type", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True)
    info = json.loads(run.stdout)
    tracks = {stream["codec_type"] for stream in info["streams"]}
    if "video" not in tracks:
        raise ValueError("没有找到视频轨道")
    return float(info["format"]["duration"]), "audio" in tracks


def extract_frames(video, frames, every, visual_only):
    args = ["ffmpeg", "-nostdin", "-v", "error", "-i", str(video), "-map", "0:v:0", "-an"]
    sampling = (["-vf", f"select=isnan(prev_selected_t)+gte(t-prev_selected_t\\,{every})",
                 "-fps_mode", "vfr"] if visual_only else ["-vf", f"fps=1/{every}"])
    output = ["-q:v", "2", "-stats_mux_pre", "pipe:1", "-stats_mux_pre_fmt",
              "{ptsi} {tbi}", str(frames / "%04d.jpg")]
    run = subprocess.run(args + sampling + output, capture_output=True, text=True)
    if not run.stdout.strip() and not any(frames.iterdir()):
        # The image muxer can exit with EINVAL when a short clip yields zero sampled frames.
        run = subprocess.run(args + ["-frames:v", "1"] + output, capture_output=True, text=True)
    if run.returncode:
        raise ValueError(f"抽帧失败：{run.stderr.strip()[-450:]}")
    times = []
    for line in run.stdout.splitlines():
        pts, timebase = line.split()
        times.append(round(float(int(pts) * Fraction(timebase)), 3))
    files = sorted(frames.glob("*.jpg"), key=lambda f: int(f.stem))
    if not files or len(files) != len(times):
        raise ValueError("抽帧数量与源时间戳不符")
    return list(zip(files, times))


def speech_model():
    from funasr import AutoModel
    return AutoModel(model="paraformer-zh", vad_model="fsmn-vad", punc_model="ct-punc", spk_model="cam++",
                      device="cpu", disable_update=True, disable_pbar=True)


def transcribe(audio, hotwords):
    model = speech_model()
    result = model.generate(input=str(audio), batch_size_s=300, hotword=" ".join(hotwords))
    return [{"start_s": round(s["start"] / 1000, 1), "end_s": round(s["end"] / 1000, 1),
             "speaker": s.get("spk"), "text": s["text"]} for s in result[0].get("sentence_info", [])]


def read_frames(samples):
    from rapidocr import RapidOCR
    ocr, records, seen = RapidOCR(), [], set()
    for path, at in samples:
        result = ocr(str(path))
        words = []
        for txt, score, box in zip(result.txts or (), result.scores or (),
                                   result.boxes if result.boxes is not None else ()):
            words.append({"text": txt, "score": round(float(score), 3), "box": box.tolist()})
        lines = sorted({word["text"] for word in words if word["score"] >= KEEP_SCORE})
        records.append({"frame": path.name, "at_s": at, "text": lines,
                        "new_text": new_lines(lines, seen), "ocr": words})
        seen.update(lines)
    return records


def archive(source, destination, every=None, hotwords=(), visual_only=False):
    source = Path(source).resolve(strict=True)
    pictures = source.is_dir() or source.suffix.lower() in IMAGES
    if every is None:
        every = 0.5 if visual_only else 30
    if not math.isfinite(every) or every <= 0:
        raise ValueError("抽帧间隔必须是正数")
    times, transcript, duration = {}, [], None
    with new_directory(destination) as stage:
        frames = stage / "frames"
        frames.mkdir()
        start = time.monotonic()
        if pictures:
            inputs = sorted(p for p in source.iterdir() if p.is_file() and p.suffix.lower() in IMAGES) if source.is_dir() else [source]
            if not inputs:
                raise ValueError("没有找到 PNG、JPEG 或 WebP 截图")
            samples = [(Path(shutil.copy2(path, frames / path.name)), None) for path in inputs]
            audio_mode = "images"
        else:
            duration, has_audio = video_info(source)
            samples = extract_frames(source, frames, every, visual_only)
            audio_mode = "skipped" if visual_only else ("transcribed" if has_audio else "no_audio")
            if audio_mode == "transcribed":
                audio = stage / "audio.wav"
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(source), "-map", "0:a:0",
                                "-vn", "-ac", "1", "-ar", "16000", str(audio)], check=True)
        times["extract_s"] = round(time.monotonic() - start, 1)
        start = time.monotonic()
        if audio_mode == "transcribed":
            transcript = transcribe(audio, hotwords)
        times["transcribe_s"] = round(time.monotonic() - start, 1)
        start = time.monotonic()
        shots = read_frames(samples)
        times["ocr_s"] = round(time.monotonic() - start, 1)
        result = {"recording": source.name, "duration_s": duration, "audio_mode": audio_mode,
                  "frame_clock": "source_pts_seconds", "timing": times, "transcript": transcript, "frames": shots}
        (stage / "archive.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording", type=Path, help="录像、截图，或同一商品的截图目录")
    parser.add_argument("out", type=Path, help="新归档目录（允许已存在的空目录）")
    parser.add_argument("--every", type=float, help="抽帧间隔秒数；直播默认 30，纯画面默认 0.5")
    parser.add_argument("--visual-only", action="store_true", help="只读画面，适用于小黄车录屏")
    parser.add_argument("--hotwords", default="")
    args = parser.parse_args()
    try:
        data = archive(args.recording, args.out, args.every, args.hotwords.split(), args.visual_only)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps({"sentences": len(data["transcript"]), "frames": len(data["frames"]), **data["timing"]}))
