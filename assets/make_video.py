import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import edge_tts
import requests

# --- KONFIGURASI DARI ENVIRONMENT ---
PIXABAY_API_KEY = os.environ["PIXABAY_API_KEY"]
TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
VOICE_NAME = os.environ.get("VOICE_NAME", "id-ID-ArdiNeural")

VIDEO_TITLE = os.environ.get("VIDEO_TITLE", "Faceless Video")
VIDEO_CAPTION = os.environ.get("VIDEO_CAPTION", "")
VIDEO_SCRIPT = os.environ["VIDEO_SCRIPT"].strip()
RAW_KEYWORDS = os.environ.get("VIDEO_KEYWORDS", "nature,city,technology,abstract")

WORK_DIR = Path("tmp_build")
WORK_DIR.mkdir(exist_ok=True)
BGM_PATH = Path("assets/bgm.mp3")


def parse_keywords(raw: str) -> list[str]:
    raw = raw.strip()
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(k).strip() for k in parsed if str(k).strip()]
    except json.JSONDecodeError:
        pass
    return [k.strip() for k in raw.split(",") if k.strip()]


def format_srt_time(seconds: float) -> str:
    ms = int(round((seconds - int(seconds)) * 1000))
    total_sec = int(seconds)
    hrs, rem = divmod(total_sec, 3600)
    mins, secs = divmod(rem, 60)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


async def generate_voice_and_srt(text: str, voice: str, audio_path: Path, srt_path: Path):
    communicate = edge_tts.Communicate(text, voice, rate="+5%", boundary="WordBoundary")
    words = []

    with open(audio_path, "wb") as audio_file:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                audio_file.write(chunk["data"])
            elif chunk["type"] in ("WordBoundary", "SentenceBoundary"):
                start = chunk["offset"] / 10_000_000
                duration = chunk["duration"] / 10_000_000
                words.append((start, start + duration, chunk["text"]))

    # Kelompokkan subtitle per 3 kata agar dinamis seperti Reels/Shorts
    srt_lines = []
    idx = 1
    chunk_size = 3
    for i in range(0, len(words), chunk_size):
        group = words[i : i + chunk_size]
        start_time = group[0][0]
        end_time = group[-1][1]
        caption_text = " ".join(w[2] for w in group).upper()
        srt_lines.append(
            f"{idx}\n{format_srt_time(start_time)} --> {format_srt_time(end_time)}\n{caption_text}\n"
        )
        idx += 1

    srt_path.write_text("\n".join(srt_lines), encoding="utf-8")


def get_media_duration(filepath: Path) -> float:
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(filepath),
    ]
    output = subprocess.check_output(cmd, text=True).strip()
    return float(output)


def download_pixabay_clip(keyword: str, save_path: Path) -> bool:
    url = "https://pixabay.com/api/videos/"
    params = {
        "key": PIXABAY_API_KEY,
        "q": keyword[:100],
        "per_page": 5,
        "safesearch": "true",
        "lang": "en",
    }

    resp = requests.get(url, params=params, timeout=30)
    resp.raise_for_status()
    hits = resp.json().get("hits", [])
    if not hits:
        return False

    # Prefer vertical clips if available, otherwise use the top result
    chosen = hits[0]
    for hit in hits:
        med = hit.get("videos", {}).get("medium", {})
        if med.get("height", 0) > med.get("width", 0):
            chosen = hit
            break

    videos = chosen.get("videos", {})
    # Pick 'large' (1080p) if available, fallback to 'medium' (720p) or 'small'
    video_url = (
        videos.get("large", {}).get("url")
        or videos.get("medium", {}).get("url")
        or videos.get("small", {}).get("url")
    )
    if not video_url:
        return False

    with requests.get(video_url, stream=True, timeout=60) as r:
        r.raise_for_status()
        with open(save_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 256):
                f.write(chunk)
    return True


def normalize_clip(input_path: Path, output_path: Path, duration: float):
    # Loop jika klip lebih pendek, lalu potong & ubah ke 1080x1920 30fps
    vf = (
        "scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,setsar=1,fps=30,format=yuv420p"
    )
    cmd = [
        "ffmpeg", "-y",
        "-stream_loop", "-1",
        "-i", str(input_path),
        "-t", f"{duration:.2f}",
        "-vf", vf,
        "-an",
        "-c:v", "libx264", "-preset", "fast", "-crf", "23",
        str(output_path),
    ]
    subprocess.run(cmd, check=True)


def render_final_video(clips: list[Path], voice_path: Path, srt_path: Path, output_path: Path):
    concat_file = WORK_DIR / "concat.txt"
    concat_file.write_text(
        "\n".join(f"file '{c.resolve()}'" for c in clips),
        encoding="utf-8",
    )

    merged_video = WORK_DIR / "merged_silent.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0",
            "-i", str(concat_file),
            "-c", "copy",
            str(merged_video),
        ],
        check=True,
    )

    # Gaya subtitle: putih tebal dengan garis tepi hitam di posisi tengah-bawah
    sub_style = (
        "FontName=DejaVu Sans,FontSize=15,Bold=1,"
        "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
        "BorderStyle=1,Outline=2,Shadow=1,Alignment=2,MarginV=85"
    )
    vf_sub = f"subtitles={srt_path.as_posix()}:force_style='{sub_style}'"

    if BGM_PATH.exists():
        # Gabungkan video + voice over + musik latar (volume 12%)
        cmd = [
            "ffmpeg", "-y",
            "-i", str(merged_video),
            "-i", str(voice_path),
            "-stream_loop", "-1", "-i", str(BGM_PATH),
            "-vf", vf_sub,
            "-filter_complex", "[1:a]volume=1.0[v];[2:a]volume=0.12[b];[v][b]amix=inputs=2:duration=first[aout]",
            "-map", "0:v", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "fast", "-crf", "23",
            "-c:a", "aac", "-b:a", "128k",
            "-shortest", "-movflags", "+faststart",
            str(output_path),
        ]
    else:
        cmd = [
            "ffmpeg", "-y",
            "-i", str(merged_video),
            "-i", str(voice_path),
            "-vf", vf_sub,
            "-map", "0:v", "-map", "1:a",
            "-c:v", "libx264", "-preset", "fast", "-crf", "23",
            "-c:a", "aac", "-b:a", "128k",
            "-shortest", "-movflags", "+faststart",
            str(output_path),
        ]
    subprocess.run(cmd, check=True)


def send_to_telegram(video_path: Path, title: str, caption: str):
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendVideo"
    full_caption = f"{title}\n\n{caption}".strip()[:1024]

    with open(video_path, "rb") as f:
        resp = requests.post(
            url,
            data={
                "chat_id": TELEGRAM_CHAT_ID,
                "caption": full_caption,
                "supports_streaming": True,
            },
            files={"video": ("faceless_video.mp4", f, "video/mp4")},
            timeout=120,
        )
    resp.raise_for_status()
    print("Video berhasil dikirim ke Telegram!")


def main():
    voice_path = WORK_DIR / "voice.mp3"
    srt_path = WORK_DIR / "subs.srt"
    final_video = WORK_DIR / "final_output.mp4"

    print("1/4 Membuat Voice Over & Subtitle dengan Edge-TTS...")
    asyncio.run(generate_voice_and_srt(VIDEO_SCRIPT, VOICE_NAME, voice_path, srt_path))
    audio_duration = get_media_duration(voice_path)
    print(f"Durasi audio: {audio_duration:.2f} detik")

    print("2/4 Mengunduh klip vertikal dari Pexels...")
    keywords = parse_keywords(RAW_KEYWORDS) or ["abstract dark", "city night", "nature", "technology"]
    clip_duration = (audio_duration + 0.5) / len(keywords)
    normalized_clips = []

    for i, kw in enumerate(keywords):
        raw_clip = WORK_DIR / f"raw_{i}.mp4"
        norm_clip = WORK_DIR / f"norm_{i}.mp4"
        ok = download_pixabay_clip(kw, raw_clip)
        if not ok:
            print(f"Keyword '{kw}' not found, using fallback...")
            ok = download_pixabay_clip("abstract", raw_clip)
        if ok:
            normalize_clip(raw_clip, norm_clip, clip_duration)
            normalized_clips.append(norm_clip)

    if not normalized_clips:
        sys.exit("Gagal mengunduh klip video dari Pexels.")

    print("3/4 Merender video final dengan FFmpeg...")
    render_final_video(normalized_clips, voice_path, srt_path, final_video)

    print("4/4 Mengirim video ke Telegram...")
    send_to_telegram(final_video, VIDEO_TITLE, VIDEO_CAPTION)


if __name__ == "__main__":
    main()
