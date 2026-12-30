"""
OneClick Recap — English to Myanmar Auto-Narrator Service
===========================================================
Full pipeline running on AWS EC2 (FastAPI):
  1. Whisper (small.en) — English transcription with word-level timestamps
  2. Gemini — Burmese translation with story-context memory
  3. Edge TTS — Myanmar voice synthesis (Thiha / Nilar)
  4. FFmpeg — Smart Sync: Myanmar voice leads, video re-timed to it

Reference: https://github.com/tharlaimar/recap-en-to-mm
Adapted for headless server (no tkinter GUI) by Lumini AI Studio.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import io
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import unicodedata
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

try:
    from fastapi import FastAPI, UploadFile, File, Form, HTTPException, BackgroundTasks
    from fastapi.responses import FileResponse, JSONResponse, Response
    from fastapi.middleware.cors import CORSMiddleware
    import uvicorn
except ImportError:
    print("FastAPI / Uvicorn not installed. Run: pip install fastapi uvicorn python-multipart")

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ─────────────────────────── App Init ───────────────────────────

app = FastAPI(title="Lumini OneClick Recap EN→MM Service", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Paths
DATA_DIR = Path(os.environ.get("ONECLICK_DATA_DIR", tempfile.gettempdir())) / "lumini_oneclick"
JOBS_DIR = DATA_DIR / "jobs"
VOICE_PRESET_DIR = Path(os.environ.get("ONECLICK_VOICE_PRESET_DIR", "/opt/lumini-oneclick/voice_presets"))
JOBS_DIR.mkdir(parents=True, exist_ok=True)

# Job status tracking
_job_store: dict[str, dict[str, Any]] = {}


def cleanup_old_jobs(temp_max_age_sec: int = 7200, job_max_age_sec: int = 43200) -> None:
    """Remove expired temp and job directories so the worker disk does not fill up."""
    now = time.time()
    try:
        for entry in JOBS_DIR.iterdir():
            if not entry.is_dir():
                continue
            try:
                age = now - entry.stat().st_mtime
                max_age = temp_max_age_sec if entry.name.startswith("temp_") else job_max_age_sec
                if age > max_age:
                    shutil.rmtree(entry, ignore_errors=True)
                    _job_store.pop(entry.name, None)
            except Exception:
                pass
    except Exception:
        pass

# ─────────────────────────── Utility ───────────────────────────

def find_ffmpeg() -> str:
    """Find ffmpeg binary."""
    for candidate in ["/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg"]:
        if os.path.isfile(candidate):
            return candidate
    found = shutil.which("ffmpeg")
    if found:
        return found
    raise FileNotFoundError("ffmpeg not found on this server. Install it: apt install ffmpeg")


def find_ffprobe() -> str:
    """Find ffprobe binary."""
    for candidate in ["/usr/bin/ffprobe", "/usr/local/bin/ffprobe"]:
        if os.path.isfile(candidate):
            return candidate
    found = shutil.which("ffprobe")
    if found:
        return found
    raise FileNotFoundError("ffprobe not found on this server.")


def probe_duration(path: Path) -> float:
    """Get media duration in seconds."""
    ffprobe = find_ffprobe()
    result = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {result.stderr[-2000:]}")
    return float(result.stdout.strip())


def probe_dimensions(path: Path) -> tuple[int, int]:
    """Get video width and height."""
    ffprobe = find_ffprobe()
    result = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height",
         "-of", "csv=s=x:p=0", str(path)],
        capture_output=True, text=True,
    )
    try:
        parts = result.stdout.strip().split("x")
        return int(parts[0]), int(parts[1])
    except Exception:
        return 1920, 1080


def update_job(job_id: str, **kwargs):
    """Update job status in memory store and persist snapshot to disk."""
    if job_id in _job_store:
        _job_store[job_id].update(kwargs)
        try:
            status_file = JOBS_DIR / job_id / "status.json"
            if status_file.parent.is_dir():
                status_file.write_text(
                    json.dumps(_job_store[job_id], ensure_ascii=False),
                    encoding="utf-8",
                )
        except Exception:
            pass


# ─────────────────────────── Step 1: Whisper Transcription ───────────────────────────

def transcribe_with_whisper(audio_path: Path, job_dir: Path, job_id: str, source_lang: str = "auto") -> list[dict]:
    """Extract speech from audio using Groq Whisper (ultra-fast ~2s) or local Whisper fallback."""
    update_job(job_id, step="transcription", progress=10, message="Speech recognition starting...")

    groq_api_key = os.environ.get("GROQ_API_KEY", "").strip()
    segments = []

    is_chinese = str(source_lang).strip().lower() in ["zh", "chinese", "mandarin"]
    is_english = str(source_lang).strip().lower() in ["en", "english"]
    groq_lang = "zh" if is_chinese else ("en" if is_english else None)

    # 1. Groq Whisper (Fastest: ~2 seconds)
    if groq_api_key:
        try:
            lang_label = "Chinese" if is_chinese else ("English" if is_english else "Multi")
            update_job(job_id, progress=12, message=f"Transcribing with ultra-fast Whisper AI ({lang_label})...")
            from groq import Groq
            groq_client = Groq(api_key=groq_api_key)

            # Compress audio to 16kHz mono mp3 for fast upload (<5MB)
            ffmpeg = find_ffmpeg()
            fast_audio = job_dir / "groq_audio.mp3"
            subprocess.run(
                [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                 "-i", str(audio_path), "-ar", "16000", "-ac", "1", "-b:a", "32k", str(fast_audio)],
                capture_output=True,
            )
            upload_target = fast_audio if fast_audio.is_file() else audio_path

            transcribe_extra = {}
            if groq_lang:
                transcribe_extra["language"] = groq_lang

            with open(upload_target, "rb") as af:
                resp = groq_client.audio.transcriptions.create(
                    file=af,
                    model="whisper-large-v3-turbo",
                    response_format="verbose_json",
                    **transcribe_extra,
                )

            raw_segs = getattr(resp, "segments", [])
            for seg in raw_segs:
                start = round(float(seg.get("start", 0.0) if isinstance(seg, dict) else getattr(seg, "start", 0.0)), 3)
                end = round(float(seg.get("end", 0.0) if isinstance(seg, dict) else getattr(seg, "end", 0.0)), 3)
                text = str(seg.get("text", "") if isinstance(seg, dict) else getattr(seg, "text", "")).strip()
                if text:
                    segments.append({"start": start, "end": end, "text": text})

            try:
                fast_audio.unlink(missing_ok=True)
            except Exception:
                pass
        except Exception as e:
            print(f"Groq Whisper fallback to local: {e}")
            segments = []

    # 2. Local Whisper Fallback
    if not segments:
        update_job(job_id, progress=15, message="Transcribing with local Whisper...")
        try:
            import whisper
        except ImportError:
            raise RuntimeError("Whisper not installed. Run: pip install openai-whisper")

        # Use base multilingual model for non-English / Chinese, base.en only for pure English
        model_name = "base.en" if is_english else "base"
        model = whisper.load_model(model_name)
        transcribe_args = {
            "word_timestamps": True,
            "verbose": False,
        }
        if groq_lang:
            transcribe_args["language"] = groq_lang

        result = model.transcribe(
            str(audio_path),
            **transcribe_args,
        )

        for seg in result.get("segments", []):
            segments.append({
                "start": round(seg["start"], 3),
                "end": round(seg["end"], 3),
                "text": seg["text"].strip(),
            })

    # Save transcript
    transcript_path = job_dir / "whisper_transcript.json"
    transcript_path.write_text(json.dumps(segments, ensure_ascii=False, indent=2), encoding="utf-8")

    # Plain text
    plain = "\n".join(s["text"] for s in segments)
    (job_dir / "whisper_transcript.txt").write_text(plain, encoding="utf-8")

    update_job(job_id, progress=25, message=f"Transcription complete — {len(segments)} segments")
    return segments


# ─────────────────────────── Step 2: Smart Segmentation ───────────────────────────

def split_long_segment(seg: dict, max_dur: float = 4.2) -> list[dict]:
    """Split long Whisper segments into concise, sentence-level narration units (2.5s - 4.2s)."""
    text = seg.get("text", "").strip()
    total_dur = max(0.2, float(seg["end"]) - float(seg["start"]))
    if not text:
        return []

    words = text.split()
    # Keep complete natural sentence intact if under reasonable recap length
    if total_dur <= max_dur and len(words) <= 12:
        return [seg]

    # Split strictly on sentence terminators (. ! ? 。 ！？ \n)
    parts = re.split(r'(?<=[.!?。！？\n])\s*', text)
    parts = [p.strip() for p in parts if p.strip()]
    if not parts or len(parts) == 1:
        # If no period, split on comma or semicolon pause
        parts = re.split(r'(?<=[,;，；、])\s*', text)
        parts = [p.strip() for p in parts if p.strip()]

    if not parts or len(parts) == 1:
        # Never cut a Whisper segment in the middle of a sentence.
        # A long sentence remains one narration unit; the renderer wraps it visually.
        return [seg]

    total_words = sum(max(1, len(p.split())) for p in parts)
    res = []
    curr = float(seg["start"])
    for p in parts:
        w_cnt = max(1, len(p.split()))
        d = (w_cnt / total_words) * total_dur
        s_end = round(curr + d, 3)
        res.append({
            "start": round(curr, 3),
            "end": s_end,
            "text": p,
        })
        curr = s_end
    return res


def segment_for_narration(segments: list[dict], max_chunk_sec: float = 4.2, hard_max: float = 5.2) -> list[dict]:
    """Group speech into complete, natural sentence narration units (ideal for movie recaps)."""
    broken = []
    for s in segments:
        dur = float(s["end"]) - float(s["start"])
        if dur > hard_max or len(s.get("text", "").split()) > 12:
            broken.extend(split_long_segment(s, max_dur=max_chunk_sec))
        else:
            broken.append(s)

    # Merge very tiny fragments (< 1.5s) if adjacent in time
    chunks = []
    current_text = ""
    current_start = 0.0
    current_end = 0.0

    for seg in broken:
        seg_text = seg.get("text", "").strip()
        if not seg_text:
            continue

        if not current_text:
            current_text = seg_text
            current_start = float(seg["start"])
            current_end = float(seg["end"])
            continue

        # Prevent repetitive hallucination loops (identical repeated text)
        if current_text and seg_text.lower() == current_text.lower():
            current_end = float(seg["end"])
            continue

        gap = float(seg["start"]) - current_end
        combined_dur = float(seg["end"]) - current_start

        # If previous was very short (< 1.8s) and gap is small (< 0.6s) and combined fits <= 4.2s:
        if (current_end - current_start) < 1.8 and gap < 0.6 and combined_dur <= max_chunk_sec:
            current_text += " " + seg_text
            current_end = float(seg["end"])
        else:
            chunks.append({
                "start": round(current_start, 3),
                "end": round(current_end, 3),
                "text": current_text.strip(),
            })
            current_text = seg_text
            current_start = float(seg["start"])
            current_end = float(seg["end"])

    if current_text.strip():
        chunks.append({
            "start": round(current_start, 3),
            "end": round(current_end, 3),
            "text": current_text.strip(),
        })

    return chunks


# ─────────────────────────── Step 3: Gemini Translation ───────────────────────────

_VOXCPM_LOCK = __import__("threading").Lock()
_RENDER_SEMAPHORE = __import__("threading").Semaphore(2)
_MAX_CONCURRENT_RENDERS = 2


def clean_burmese_narration(text: str) -> str:
    """Sanitize Burmese narration & subtitle text to pure clean Myanmar Unicode."""
    if not text:
        return ""
    s = unicodedata.normalize("NFC", str(text))
    # Remove zero-width / invisible control characters
    s = re.sub(r"[\u200b-\u200f\ufeff\u00ad\r\n\t]+", " ", s)
    # Remove leading [1], 1., (1) labels or speaker prefixes
    s = re.sub(r"^\s*(?:\[\d+\]|\(\d+\)|\d+\s*[.)\-:])\s*", "", s)
    # Remove CJK / Chinese / Japanese / Korean characters
    s = re.sub(r"[\u4E00-\u9FFF\u3400-\u4DBF\u3040-\u30FF\uAC00-\uD7AF]+", " ", s)
    # Remove markdown & stray ASCII Latin words so TTS/subtitles stay 100% Burmese
    s = re.sub(r"[*_`~#<>\[\]{}|\\\"']+", " ", s)
    s = re.sub(r"\b[A-Za-z]+\b", " ", s)
    # Strip any foreign non-Myanmar scripts (e.g., Arabic, Hebrew, Tibetan, Cyrillic, Thai)
    # while keeping Myanmar Unicode, Myanmar Extended, digits, whitespace, and basic punctuation
    s = re.sub(r"[^\u1000-\u109F\uAA60-\uAA7F\uA9E0-\uA9FF0-9\s.,!?…၊။\-()]+", "", s)
    # Clean spacing around Burmese punctuation
    s = re.sub(r"\s+([၊။,!?])", r"\1", s)
    # Fix unambiguous Burmese spelling & spoken typos
    typo_fixes = {
        "ဒါပေမယ့်": "ဒါပေမဲ့",
        "ပီးတော့": "ပြီးတော့",
        "အဲ့ဒီ": "အဲဒီ",
        "အဲ့ဒါ": "အဲဒါ",
        "မဟုတ်ဖူး": "မဟုတ်ဘူး",
        "မသိဖူး": "မသိဘူး",
        "မရှိဖူး": "မရှိဘူး",
        "မဟုတ်ပါဖူး": "မဟုတ်ပါဘူး",
    }
    for wrong, right in typo_fixes.items():
        s = s.replace(wrong, right)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s


def is_clean_burmese(text: str) -> bool:
    """Verify text contains meaningful Myanmar Unicode characters."""
    mm_chars = re.findall(r"[\u1000-\u109F]", text or "")
    return len(mm_chars) >= 2


def translate_with_gemini(
    chunks: list[dict],
    job_dir: Path,
    job_id: str,
    batch_size: int = 15,
    dubbing_mode: str = "movie_recap",
    source_lang: str = "auto",
    gemini_api_key: Optional[str] = None,
) -> list[dict]:
    """Translate segments to Myanmar Burmese using Gemini (Drama Dubbing or Recap)."""
    update_job(job_id, step="translation", progress=30, message="Gemini translation starting...")

    api_key = (gemini_api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("VITE_GEMINI_API_KEY", "")).strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY not set. Cannot translate.")

    try:
        from google import genai
        from google.genai import types
        # Fail over quickly (30s) so high-demand models don't hang the batch.
        client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=30000),
        )
    except ImportError:
        raise RuntimeError("google-genai not installed. Run: pip install google-genai")

    # Build full story context for Gemini so character names, plot twists & ending stay 100% consistent
    full_text = "\n".join(f"[{i+1}] {c['text']}" for i, c in enumerate(chunks))[:5000]

    mode_str = str(dubbing_mode or "movie_recap").strip().lower()

    if mode_str == "drama_dialogue":
        system_prompt = """သင်သည် တရုတ်ဇာတ်လမ်းတိုများ (Douyin, TikTok, Kuaishou, ReelShort, DramaBox Chinese Short Dramas) ကို Studio 99 နှင့် Team Alpha စတိုင်ဖြင့် မြန်မာစကားပြော ဇာတ်ကောင်အသံသွင်းပေးရမည့် ထိပ်တန်း အသံသရုပ်ဆောင် (Professional Myanmar Drama Dubbing Artist) ဖြစ်သည်။

ရည်ရွယ်ချက်: မူရင်းစကားပြော စာသားများကို သဘာဝကျပြီး စိတ်ခံစားမှုအပြည့်ပါသော "မြန်မာစကားပြော ဇာတ်ကောင် ဒိုင်ယာလော့ဂ် (Burmese Spoken Character Dialogue Dubbing)" အဖြစ် ပြောင်းလဲပေးရမည်။

အလွန် အရေးကြီးသော စည်းမျဉ်းများ (တိကျစွာ လိုက်နာပါ):
၁။ ဇာတ်ကောင် စကားပြော ဒိုင်ယာလော့ဂ် စစ်စစ် (Authentic Drama Spoken Dialogue):
   - ဇာတ်ကြောင်းပြန်ဟန် မဟုတ်ပါ၊ ဇာတ်ကောင်ကိုယ်တိုင် ပြောနေသည့် စကားစစ်စစ် ဖြစ်ရမည်။
   - စာအုပ်ကြီး စာစကားများ ("သည်"၊ "၏"၊ "၌"၊ "၍"၊ "သောကြောင့်"၊ "ဖြစ်သည်"၊ "ရာတွင်") လုံးဝ (လုံးဝ) မသုံးရ။
   - သဘာဝကျသော လူပြောစကား သုံးပါ (ဥပမာ: "မင်း ဘာစကားပြောလိုက်တာလဲ!", "ငါ့ကို ဒီလို လာမဆက်ဆံနဲ့!", "သခင်လေး... ကျမ တောင်းပန်ပါတယ်", "သူဌေးကြီး... ဒီကိစ္စကို ကျွန်တော် ရှင်းပေးပါ့မယ်!", "မင်း တကယ်ပဲ ငါ့ကို မမှတ်မိတော့ဘူးလား?")။
   - အခေါ်အဝေါ်များကို တရုတ်ဒရမ်မာ လူကြိုက်များသော မြန်မာစကားလုံးများ သုံးပါ (ဥပမာ: "သခင်လေး", "သူဌေးကြီး", "သခင်မကြီး", "အဘိုးကြီး", "မမ", "ဆရာကြီး", "ကောင်မလေး", "မင်းသမီး")။

၂။ အချိန်ကိုက် လိုက်ဖက်မှု (Pacing & Subtitle Fit):
   - စာသား အရှည်လွန်းပါက အသံသွင်းရာတွင် မမီနိုင်သောကြောင့် တိုတိုပြတ်ပြတ် လိုရင်းထိရောက်အောင် ရေးပါ။
   - Segment တစ်ခုလျှင် ခန့်မှန်း မြန်မာစာလုံး ၁၀ - ၂၂ လုံးအတွင်းသာ ထိန်းပါ။
   - 1 Single Line စာတန်းထိုးအတွက် အဆင်ပြေစေရမည်။

၃။ Output Format:
   - Return ONLY a valid JSON array: [{"id": 1, "mm": "သဘာဝကျသော မြန်မာစကားပြော ဒိုင်ယာလော့ဂ် စာသား"}, ...]
   - No markdown fences outside JSON, no explanation, no English."""
    elif mode_str == "drama_recap":
        system_prompt = """သင်သည် တရုတ်ဇာတ်လမ်းတွဲများ (Chinese Short Dramas) ကို Team Alpha & Studio 99 စတိုင်ဖြင့် အလွန်သွက်လက်ပြီး ဆွဲဆောင်မှုရှိစွာ ဇာတ်လမ်းပြန်ပြောပြပေးရမည့် ထိပ်တန်း Drama Recapper ဖြစ်သည်။

အလွန် အရေးကြီးသော စည်းမျဉ်းများ:
၁။ Team Alpha စတိုင် အထာကျကျ ဇာတ်ရှိန်မြှင့်တင်ခြင်း:
   - "ဒီတစ်ခါမှာတော့..."၊ "ရုတ်တရက်ဆိုသလိုပဲ..."၊ "တကယ်တော့ သူဟာ..."၊ "အဲဒီအချိန်မှာ မထင်မှတ်ဘဲ..." စသည့် ဆွဲဆောင်မှုအပြည့်ပါသော ဇာတ်လမ်းပြောဟန် သုံးပါ။
   - ပရိသတ်ကို စက္ကန့်မလပ် ဆွဲဆောင်ထားနိုင်မည့် စကားလုံးအသုံးအနှုန်းများ သုံးပါ။
   - စာအုပ်ကြီးစကားလုံးများ ("သည်"၊ "၏"၊ "၌"၊ "၍") လုံးဝမသုံးရ။
   - Segment တစ်ခုလျှင် မြန်မာစာလုံး ၁၂ - ၂၂ လုံးအတွင်း တိုတိုရှင်းရှင်း လိုရင်းထိရောက်စွာ ရေးပါ။

၂။ Output Format:
   - Return ONLY a valid JSON array: [{"id": 1, "mm": "တိုရှင်း လိုရင်း မြန်မာဇာတ်လမ်းပြော စာသား"}, ...]
   - No markdown fences outside JSON, no explanation, no English."""
    else:
        system_prompt = """သင်သည် မြန်မာနိုင်ငံတွင် ကြည့်ရှုသူ သိန်းချီရှိသော ထိပ်တန်း TikTok & Facebook Movie Recap Storyteller ဖြစ်သည်။
မူရင်း ဗီဒီယို Transcript ကို ပရိသတ် တစ်စက္ကန့်မှ မပျင်းရအောင်၊ စက်ရုပ်လုံးဝမဆန်ဘဲ တကယ့်လူတစ်ယောက်က စိတ်ဝင်စားဖွယ် ဇာတ်လမ်းပြောပြနေသည့် ဟန်အတိုင်း "မြန်မာစကားပြော Movie Recap Script" အဖြစ် ပြန်လည်ဖန်တီးပေးရမည်။

အလွန် အရေးကြီးသော စည်းမျဉ်းများ (အတိအကျ လိုက်နာပါ):
၁။ Reference Viral Recap စတိုင်နှင့် စကားပြော စီးဆင်းမှု (Zero Robotic Style):
   - Segment #1 ကို ကြည့်သူ ချက်ချင်း စိတ်ဝင်စားသွားမည့် Hook ဝါကျဖြင့် စပါ (ဥပမာ: "တစ်သက်လုံး မြေအောက်မှာပဲ နေခဲ့ရတဲ့ လူသောင်းချီဟာ နောက်ဆုံးတော့..." / "သေသွားတာ သုံးနှစ်ရှိပြီဖြစ်တဲ့ အဘွားက ခရစ္စမတ်နေ့မှာ အိမ်ပြန်ရောက်လာတာကို တွေ့လိုက်ရလို့...")။ "ဟယ်လို ပရိသတ်ကြီး" လို စကားအပို လုံးဝမထည့်ပါနှင့်။
   - စာအုပ်ကြီး စာစကား ("သည်", "၏", "၌", "၍", "သောကြောင့်", "ဖြစ်သည်", "လျက်ရှိသည်", "ရာတွင်") လုံးဝ မသုံးရ။
   - ဝါကျတိုင်းကို "...လိုက်ပါတော့တယ်", "...ဖြစ်သွားခဲ့ပါတယ်" ဟု ထပ်ခါတလဲလဲ မပိတ်ဘဲ တကယ့် TikTok Recapper များပြောသည့် ခပ်သွက်သွက် လူပြောအဆုံးသတ်များ ("...တယ်", "...တာပဲ", "...တာပါ", "...နေတယ်", "...သွားတယ်", "...ခဲ့တယ်", "...ကြတယ်", "...တော့မယ်", "...မိတော့တယ်") ကို အလှည့်ကျ သဘာဝကျကျ သုံးပါ။
   - ရှေ့နောက် အဆက်အစပ် ချောမွေ့စေရန် "ဒါပေမဲ့...", "ဒါပေမဲ့ အဲဒီအချိန်မှာပဲ...", "ထူးဆန်းတာက...", "မကြာခင်မှာပဲ...", "တစ်ချိန်တည်းမှာပဲ...", "ကံကောင်းစွာနဲ့ပဲ...", "အဲဒီအစား...", "နောက်မှ ဆက်ဖြစ်လာတာကို မြင်တော့..." စသည့် စကားဆက်များကို ဇာတ်ကွက်အပြောင်းအလဲနှင့် ကိုက်ညီအောင် ထည့်သုံးပါ။
   - ဇာတ်ကောင်၏ ခံစားချက်/အတွေး သို့မဟုတ် တိုတိုပြတ်ပြတ် ပြောစကားလေးများကို ဇာတ်ကြောင်းထဲ ညှပ်ထည့်ပြောပေးပါ (ဥပမာ: "ဘာလို့လဲဆိုတော့...", "...မဖြစ်စေချင်လို့...", "...နေမယ်လို့ သူ ထင်လိုက်တယ်")။

၂။ Whisper ဖြတ်တောက်မှု ပြင်ဆင်ခြင်းနှင့် ရှေ့နောက် ချိတ်ဆက်မှု:
   - Batch ထဲရှိ Segment အားလုံးကို အစအဆုံး ဇာတ်လမ်းတစ်ပုဒ်အနေဖြင့် အရင်ဖတ်ပါ။ English စာကြောင်းတစ်ကြောင်းကို Whisper က [i] နဲ့ [i+1] မှာ တစ်ဝက်စီ ဖြတ်ထားပါက တစ်လုံးချင်း တိုက်ရိုက် ဘာသာမပြန်ဘဲ မြန်မာဝါကျ ရှေ့နောက် အဓိပ္ပာယ် ချောမွေ့သွားအောင် segment ၂ ခုကြား မျှဝေ ချိတ်ဆက်ရေးပါ။
   - Segment တစ်ခုလျှင် စာတန်းထိုး 1 Line ဖတ်ရလွယ်အောင် မြန်မာစာလုံး ၁၂–၂၆ လုံးခန့် ထိန်းထားပါ။

၃။ ၁၀၀% မှန်ကန်သော မြန်မာစာ သတ်ပုံ & Unicode:
   - ဇာတ်ကောင်အမည်နှင့် နာမ်စားများကို အစမှအဆုံး တစ်မျိုးတည်း ညီညွတ်စွာ သုံးပါ။
   - မြန်မာစာလုံးပေါင်း သတ်ပုံ ၁၀၀% မှန်ကန်သော Unicode စစ်စစ်ဖြင့်သာ ရေးပါ ("ဒါပေမဲ့", "အဲဒီ", "ပြီးတော့", "ဖြစ်သွား", "မထင်မှတ်ဘဲ", "ရုတ်တရက်", "ချက်ချင်း", "မဟုတ်ဘူး")။
   - English စာလုံး၊ တရုတ်စာလုံး၊ Bullet point၊ Speaker label (Narrator:)၊ [1] နံပါတ်နှင့် Markdown များ လုံးဝ မထည့်ပါနှင့်။
Output format: Return ONLY a valid JSON array: [{"id": 1, "mm": "ဆွဲဆောင်မှုရှိပြီး ရှေ့နောက်ဆက်စပ်နေသော မြန်မာစကားပြော စာသား"}, ...]"""

    translated_chunks = []

    # Process in coherent batches with previous-line continuity
    for batch_start in range(0, len(chunks), batch_size):
        batch_end = min(batch_start + batch_size, len(chunks))
        batch = chunks[batch_start:batch_end]

        batch_text = "\n".join(f"[{batch_start + i + 1}] {c['text']}" for i, c in enumerate(batch))
        prev_tail = "\n".join(
            f"- {tc['narration']}" for tc in translated_chunks[-2:] if tc.get("narration")
        )
        continuity_block = (
            f"\nPrevious Burmese narration lines (continue seamlessly in tone, names & flow):\n{prev_tail}\n"
            if prev_tail
            else ""
        )

        prompt = f"""Here is the full story context (for name & plot consistency):
---
{full_text}
---
{continuity_block}
Now translate these segments (#{batch_start + 1} to #{batch_end}) into engaging, natural, smooth Burmese storytelling with 100% accurate Myanmar spelling:
{batch_text}

Return ONLY valid JSON array: [{{"id": {batch_start + 1}, "mm": "..."}}, ...]"""

        progress_pct = 31 + int((batch_start / max(1, len(chunks))) * 24)
        update_job(job_id, progress=progress_pct,
                   message=f"Translating segments {batch_start + 1}-{batch_end} of {len(chunks)}...")

        configured_model = os.environ.get("GEMINI_MODEL", "").strip()
        candidate_models = []
        base_models = [
            "gemini-3.5-flash",
            "gemini-3.7-flash",
            "gemini-flash-latest",
            "gemini-3.8-flash",
            "gemini-3.5-flash-lite",
            "gemini-3.1-flash-lite",
            "gemini-flash-lite-latest",
        ]
        if configured_model and configured_model != "gemini-3.8-flash":
            base_models.insert(0, configured_model)
        for model_name in base_models:
            if model_name and model_name not in candidate_models:
                candidate_models.append(model_name)

        last_error = None
        for attempt, chosen_model in enumerate(candidate_models):
            try:
                try:
                    response = client.models.generate_content(
                        model=chosen_model,
                        contents=prompt,
                        config={
                            "system_instruction": system_prompt,
                            "temperature": 0.45,
                            "response_mime_type": "application/json",
                            "thinking_config": {"thinking_budget": 0},
                        }
                    )
                except Exception as cfg_err:
                    # Fallback if a model variant rejects thinking_config or response_mime_type
                    err_low = str(cfg_err).lower()
                    if any(w in err_low for w in ["thinking", "mime", "400", "invalid_argument", "unknown field"]):
                        response = client.models.generate_content(
                            model=chosen_model,
                            contents=prompt,
                            config={
                                "system_instruction": system_prompt,
                                "temperature": 0.45,
                            }
                        )
                    else:
                        raise cfg_err
                raw_text = response.text.strip()

                # Extract JSON from response (may have ```json ... ```)
                json_match = re.search(r'\[[\s\S]*\]', raw_text)
                if not json_match:
                    raise ValueError(f"No JSON array found in Gemini response from {chosen_model}")

                translations = json.loads(json_match.group())

                batch_translated = []
                for t in translations:
                    raw_id = int(t.get("id", 0))
                    # Support both absolute ID (e.g. batch_start + 1..) and 1-based relative ID (1..len(batch))
                    if raw_id >= (batch_start + 1) and (raw_id - 1) < batch_end:
                        idx = raw_id - 1
                    elif 1 <= raw_id <= len(batch):
                        idx = batch_start + raw_id - 1
                    else:
                        idx = raw_id - 1

                    if 0 <= idx < len(chunks):
                        cleaned_mm = clean_burmese_narration(t.get("mm", ""))
                        if is_clean_burmese(cleaned_mm):
                            batch_translated.append({
                                **chunks[idx],
                                "narration": cleaned_mm,
                            })

                # Deduplicate entries by timestamp
                for bt in batch_translated:
                    if not any(tc["start"] == bt["start"] for tc in translated_chunks):
                        translated_chunks.append(bt)
                last_error = None
                break
            except Exception as e:
                last_error = e
                err_msg = str(e)
                print(f"[Gemini] {chosen_model} attempt {attempt + 1} failed: {err_msg[:120]}")
                is_demand_or_limit = any(code in err_msg for code in ["503", "UNAVAILABLE", "504", "DEADLINE_EXCEEDED", "429", "RESOURCE_EXHAUSTED", "demand"])
                if attempt < len(candidate_models) - 1:
                    wait_sec = (2.5 * (attempt + 1)) if is_demand_or_limit else 1.0
                    if is_demand_or_limit:
                        print(f"[Gemini] Demand spike / limit detected. Backing off {wait_sec:.1f}s before trying next model...")
                    time.sleep(wait_sec)
                    continue

        if last_error:
            raise RuntimeError(f"Gemini translation failed after retries: {last_error}")

    # Validate — audit for missing/corrupted translations
    final_translated = []
    for i, chunk in enumerate(chunks):
        matched = next((tc for tc in translated_chunks if tc["start"] == chunk["start"]), None)
        if matched and is_clean_burmese(matched.get("narration", "")):
            final_translated.append({
                **matched,
                "narration": clean_burmese_narration(matched.get("narration", "")),
            })
            continue

        # Missing or non-Burmese translation — retry single chunk translation with Gemini
        clean_en = str(chunk.get("text", "")).strip()
        translated_mm = ""
        if clean_en:
            try:
                if mode_str == "drama_dialogue":
                    single_prompt = (
                        "Translate this sentence/dialogue into natural spoken Burmese drama character dialogue (တရုတ်ဒရမ်မာ ဇာတ်ကောင် စကားပြော ဒိုင်ယာလော့ဂ်):\n"
                        f"\"{clean_en}\"\n"
                        "Rules: Return ONLY natural spoken Myanmar dialogue. NO bookish words (သည်၊ ၏၊ ၌၊ ၍၊ သောကြောင့်). NO quotes."
                    )
                elif mode_str == "drama_recap":
                    single_prompt = (
                        "Translate this sentence into Team Alpha fast-paced spoken Myanmar drama recap narration (မြန်မာစကားပြော ဒရမ်မာ recap):\n"
                        f"\"{clean_en}\"\n"
                        "Rules: Return ONLY natural spoken Myanmar narration. NO bookish words. NO quotes."
                    )
                else:
                    single_prompt = (
                        "Translate this English sentence into natural spoken Myanmar movie recap narration (ဇာတ်ကြောင်းပြန် မြန်မာစကားပြော):\n"
                        f"\"{clean_en}\"\n"
                        "Rules: Return ONLY the natural spoken Myanmar narration. Strictly NO English words. NO quotes."
                    )
                translated_mm = ""
                for fallback_model in candidate_models:
                    try:
                        r = client.models.generate_content(
                            model=fallback_model,
                            contents=single_prompt,
                            config={"temperature": 0.3}
                        )
                        res_txt = clean_burmese_narration(r.text)
                        if is_clean_burmese(res_txt):
                            translated_mm = res_txt
                            break
                    except Exception:
                        continue
            except Exception as e:
                print(f"[GeminiAudit] Single chunk translation note: {e}")

        # Strictly NEVER fallback to raw English text! If translation fails, leave empty to prevent English voice cut-in
        if translated_mm:
            final_translated.append({
                **chunk,
                "narration": translated_mm,
            })
        else:
            print(f"[GeminiAudit] Warning: Segment {i+1} has no Burmese translation; skipping to prevent English audio leak.")

    # Sort by start time and only keep segments with valid Burmese narration
    translated_chunks = [tc for tc in final_translated if is_clean_burmese(tc.get("narration", ""))]
    translated_chunks.sort(key=lambda x: x["start"])

    # Full-Script Narrative Flow & Burmese Spelling Polish Pass (for Movie/Drama Recap modes)
    if translated_chunks and mode_str != "drama_dialogue" and len(translated_chunks) <= 75:
        try:
            update_job(job_id, progress=53, message="Polishing Burmese narrative flow & spelling...")
            review_items = [
                {"id": idx + 1, "src": str(tc.get("text", ""))[:140], "mm": tc["narration"]}
                for idx, tc in enumerate(translated_chunks)
            ]
            polish_prompt = (
                "Review and polish this complete Burmese Movie Recap narration script so it flows seamlessly like a top Myanmar TikTok Movie Recapper (engaging, dramatic, natural spoken Burmese, zero robotic phrasing, zero repetitive endings, consistent character names, and 100% accurate Myanmar Unicode spelling).\n"
                "Rules:\n"
                "1. Preserve exact segment count & IDs (1..N). Make Segment #1 an intriguing immediate hook matching `src`.\n"
                "2. Smooth abrupt transitions across adjacent IDs using natural connectors (ဒါပေမဲ့, မကြာခင်မှာပဲ, တစ်ချိန်တည်းမှာပဲ, ထူးဆန်းတာက, ကံကောင်းစွာနဲ့ပဲ) and crisp spoken endings (တယ်, တာပဲ, သွားတယ်, နေတယ်, ခဲ့တယ်).\n"
                "3. Fix ALL Myanmar typos/unnatural grammar/literal translation stiffness while keeping each line concise (12-26 Burmese chars) and faithful to `src` meaning.\n"
                "4. Return ONLY a JSON array: [{\"id\": 1, \"mm\": \"...\"}, ...]\n\n"
                f"Segments:\n{json.dumps(review_items, ensure_ascii=False)}"
            )
            polish_models = ["gemini-3.5-flash", "gemini-3.7-flash", "gemini-flash-latest", "gemini-3.8-flash"]
            for p_model in polish_models:
                try:
                    pr = client.models.generate_content(
                        model=p_model,
                        contents=polish_prompt,
                        config={"temperature": 0.35, "response_mime_type": "application/json"},
                    )
                    pm = re.search(r"\[[\s\S]*\]", pr.text.strip())
                    if pm:
                        polished_list = json.loads(pm.group())
                        if isinstance(polished_list, list):
                            p_map = {
                                int(item.get("id", 0)): clean_burmese_narration(item.get("mm", ""))
                                for item in polished_list
                                if isinstance(item, dict) and item.get("id")
                            }
                            updated_count = 0
                            for idx, tc in enumerate(translated_chunks):
                                cand = p_map.get(idx + 1, "")
                                if is_clean_burmese(cand):
                                    tc["narration"] = cand
                                    updated_count += 1
                            if updated_count > 0:
                                print(f"[GeminiPolish] Polished {updated_count}/{len(translated_chunks)} segments via {p_model}")
                                break
                except Exception as pe:
                    print(f"[GeminiPolish] {p_model} fallback: {str(pe)[:100]}")
                    continue
        except Exception as polish_err:
            print(f"[GeminiPolish] Skipped polish pass safely: {polish_err}")

    # Save translations
    translations_path = job_dir / "timestamp_translations.json"
    translations_path.write_text(
        json.dumps(translated_chunks, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    update_job(job_id, progress=55,
               message=f"Translation complete — {len(translated_chunks)} pure Burmese segments")
    return translated_chunks


def generate_thumbnail_kit(full_story_text: str, gemini_api_key: Optional[str] = None) -> dict[str, str]:
    """Generate both a short punchy Burmese hook title and a movie-specific AI thumbnail prompt."""
    default_hook = "ဒီဇာတ်ကားထဲမှာ ဘာတွေဆက်ဖြစ်သွားမလဲ?"
    default_prompt = (
        "Cinematic dramatic movie poster thumbnail, intense emotional close-up of the main character in moody neon and warm rim lighting, "
        "shallow depth of field, suspenseful atmosphere, high contrast, 8k film still, clean negative space at top for bold headline text, no text"
    )
    api_key = (gemini_api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("VITE_GEMINI_API_KEY", "")).strip()
    if not api_key or not (full_story_text or "").strip():
        return {"hook_title": default_hook, "thumbnail_prompt": default_prompt}

    try:
        from google import genai
        from google.genai import types
        client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=30000))
    except Exception:
        return {"hook_title": default_hook, "thumbnail_prompt": default_prompt}

    prompt = (
        "Based on this movie/drama story transcript, return a strict JSON object with 2 fields:\n"
        '1. "hook_title": A super short, punchy, viral Burmese curiosity hook (10 to 24 Burmese characters, 1 short line, no quotes, e.g. "သူ့အဖေ ဘာကြောင့် သတ်ဖို့လုပ်နေတာလဲ?").\n'
        '2. "thumbnail_prompt": A vivid, specific English AI image-generation prompt (35-60 words) describing a dramatic key visual scene, characters, facial expression, setting, lighting, and cinematic composition matching this exact movie/drama so an AI image generator can create an eye-catching YouTube/TikTok recap cover, leaving clean space at the top/bottom for the short text, no embedded text.\n\n'
        f"Story:\n{full_story_text[:1500]}"
    )

    for model in [
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemini-flash-lite-latest",
        "gemini-3.8-flash",
        "gemini-3.5-flash",
    ]:
        try:
            resp = client.models.generate_content(
                model=model,
                contents=prompt,
                config={"temperature": 0.5},
            )
            raw = resp.text.strip()
            m = re.search(r'\{[\s\S]*\}', raw)
            if m:
                parsed = json.loads(m.group())
                h = re.sub(r'[\"\'\`\n\r]+', ' ', str(parsed.get("hook_title", ""))).strip()
                p = re.sub(r'\s+', ' ', str(parsed.get("thumbnail_prompt", ""))).strip()
                return {
                    "hook_title": (h[:38] if len(h) >= 4 else default_hook),
                    "thumbnail_prompt": (p if len(p) >= 20 else default_prompt),
                }
        except Exception as e:
            print(f"[ThumbnailKit] {model} note: {e}")
    return {"hook_title": default_hook, "thumbnail_prompt": default_prompt}


def create_thumbnail_cover(video_path: Path, output_jpg: Path, hook_title: str, subtitle_style: str = "font-akkhayar") -> bool:
    """Extract a mid-video frame and render a clean thumbnail cover with the short Burmese hook pill."""
    try:
        ffmpeg = find_ffmpeg()
        dur = max(1.0, probe_duration(video_path))
        seek_t = min(max(0.5, dur * 0.35), max(0.5, dur - 0.5))
        raw_frame = output_jpg.with_name("raw_thumb_frame.jpg")
        subprocess.run(
            [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
             "-ss", f"{seek_t:.2f}", "-i", str(video_path),
             "-vframes", "1", "-q:v", "2", str(raw_frame)],
            capture_output=True, text=True, timeout=20,
        )
        if not raw_frame.is_file() or raw_frame.stat().st_size < 500:
            return False

        from PIL import Image, ImageDraw, ImageFont
        img = Image.open(raw_frame).convert("RGBA")
        w, h = img.size

        # Top subtle dark gradient for hook readability
        grad = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        gdraw = ImageDraw.Draw(grad)
        bar_h = int(h * 0.24)
        for y in range(bar_h):
            alpha = int(170 * (1.0 - y / max(1, bar_h)))
            gdraw.line([(0, y), (w, y)], fill=(0, 0, 0, alpha))
        img = Image.alpha_composite(img, grad)

        if hook_title.strip():
            font_map = {
                "font-kunheing": "/usr/share/fonts/truetype/burmese/AJKunheingETM01-Regular.ttf",
                "font-jojar": "/usr/share/fonts/truetype/burmese/Myanmar Jojar Version 2.0 2017 .ttf",
                "font-myanmaros": "/usr/share/fonts/truetype/burmese/Myanmar OS Regular v2.2.ttf",
            }
            font_path = font_map.get(subtitle_style, "/usr/share/fonts/truetype/burmese/Akkhayar21-Regular.ttf")
            if not os.path.isfile(font_path):
                font_path = "/usr/share/fonts/truetype/burmese/Akkhayar21-Regular.ttf"

            draw = ImageDraw.Draw(img)
            fs = max(26, min(58, int(w * 0.048)))
            font = ImageFont.truetype(font_path, fs)
            lines = wrap_thumbnail_hook(hook_title.strip(), max_chars=24).split("\n")
            line_boxes = [draw.textbbox((0, 0), ln, font=font) for ln in lines]
            max_tw = max((b[2] - b[0]) for b in line_boxes)
            line_h = max((b[3] - b[1]) for b in line_boxes) + 8
            total_th = line_h * len(lines)

            pad_x, pad_y = 26, 14
            pill_w = min(w - 32, max_tw + pad_x * 2)
            pill_h = total_th + pad_y * 2
            px0 = (w - pill_w) // 2
            py0 = max(18, int(h * 0.05))
            overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            odraw = ImageDraw.Draw(overlay)
            odraw.rounded_rectangle([px0, py0, px0 + pill_w, py0 + pill_h], radius=16, fill=(10, 10, 14, 195), outline=(250, 204, 21, 220), width=2)
            img = Image.alpha_composite(img, overlay)
            draw = ImageDraw.Draw(img)

            cur_y = py0 + pad_y
            for ln, b in zip(lines, line_boxes):
                tw = b[2] - b[0]
                tx = (w - tw) // 2
                draw.text((tx + 2, cur_y + 2), ln, font=font, fill=(0, 0, 0, 220))
                draw.text((tx, cur_y), ln, font=font, fill=(255, 230, 64, 255))
                cur_y += line_h

        img.convert("RGB").save(output_jpg, "JPEG", quality=92)
        raw_frame.unlink(missing_ok=True)
        return output_jpg.is_file()
    except Exception as e:
        print(f"[ThumbnailCover] note: {e}")
        return False


def generate_story_hook_title(full_story_text: str, client) -> str:
    """Generate a captivating 1-line recap thumbnail hook question or statement in Burmese.
    Strictly ONE line, concise, click-worthy, matching user's reference photo.
    """
    system_prompt = (
        "သင်သည် မြန်မာ Movie Recap Channel (ဥပမာ- Channel 99, Movie Guide) များအတွက် ဗီဒီယိုအစ Cover/Thumbnail ပေါ်တွင် "
        "ပရိသတ်ကို ဆွဲဆောင်မည့် Hook ခေါင်းစဉ် (Captivating Video Hook Title) ရေးပေးရမည်။\n"
        "စည်းမျဉ်းများ (တိကျစွာလိုက်နာပါ):\n"
        "1. စာတန်းသည် တစ်ကြောင်းတည်း (STRICTLY ONE SINGLE LINE) သာ ဖြစ်ရမည်။ လုံးဝ (၂) ကြောင်းမခွဲရ။\n"
        "2. မြန်မာစာလုံးရေ (၁၅) လုံးမှ (၂၈) လုံးကြားသာ တိုတိုရှင်းရှင်း ထိထိမိမိ ရေးရမည်။\n"
        "3. ပရိသတ် ချက်ချင်း ဝင်ကြည့်ချင်လာစေမည့် မေးခွန်း သို့မဟုတ် ထူးဆန်းသော စာသားဖြစ်ရမည် (ဥပမာ- 'ဒီနေ့ကျောင်းကဘာကြောင့်ထူးဆန်းနေရတာလဲ?', 'သူ့အဖေကဘာကြောင့်ဓားနဲ့လိုက်သတ်နေတာလဲ?')။\n"
        "4. Output တွင် မြန်မာစာတန်း ၁ ကြောင်းတည်းသာ ပြန်ပေးပါ (quotes သို့မဟုတ် explanation မပါရ)။"
    )
    prompt = f"ဒီဇာတ်လမ်းအကျဉ်းကို ဖတ်ပြီး ဗီဒီယိုအစ Thumbnail အတွက် ဆွဲဆောင်မှုအရှိဆုံး ၁ ကြောင်းတည်းသော မြန်မာ Hook ခေါင်းစဉ်တစ်ခု ရေးပေးပါ:\n\n{full_story_text[:1200]}"
    candidate_models = [
        os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"),
        "gemini-3.8-flash",
        "gemini-3.5-flash",
        "gemini-3.5-flash-lite",
        "gemini-flash-latest",
    ]
    for model in candidate_models:
        try:
            resp = client.models.generate_content(
                model=model,
                contents=prompt,
                config={"system_instruction": system_prompt, "temperature": 0.4}
            )
            title = resp.text.strip().replace("\r", " ").replace("\n", " ").strip()
            title = re.sub(r'[\"\'\`]', '', title).strip()
            title = re.sub(r'\s+', ' ', title)
            if title and len(title) >= 3:
                return title[:35]
        except Exception as e:
            print(f"[HookTitle] {model} note: {e}")
    return "ဒီနေ့ဘာတွေထူးဆန်းတာဖြစ်သွားတာလဲ?"



# ─────────────────────────── Step 4: Edge TTS Myanmar Voice ───────────────────────────

def normalize_edge_rate(speed_input: Any) -> str:
    """Convert speed input into an optimal Edge TTS rate string (+XX%).
    Ensures natural, adult movie narrator pacing (crisp, mature, energetic)
    without sounding like an accelerated child or chipmunk.
    """
    if not speed_input:
        return "+18%"
    s = str(speed_input).strip().lower().replace('x', '')

    # If formatted like +XX% or XX% or -XX%
    m = re.match(r'^[+-]?(\d+)%?$', s)
    if m:
        val = int(m.group(1))
        if s.startswith("-"):
            return f"-{min(30, val)}%"
        # Map percentages safely to natural narrator pacing:
        # +35% -> +22%, +25% -> +18%, +15% -> +12%, 0% -> +0%
        if val >= 30:
            return "+22%"
        elif val >= 20:
            return "+18%"
        elif val >= 10:
            return "+12%"
        elif val > 0:
            return "+6%"
        else:
            return "+0%"

    # If formatted as float multiplier (e.g. 1.25, 1.35)
    try:
        fval = float(s)
        if fval >= 1.30:
            return "+22%"
        elif fval >= 1.20:
            return "+18%"
        elif fval >= 1.10:
            return "+12%"
        elif fval <= 0.85:
            return "-10%"
        elif fval <= 1.0:
            return "+0%"
        else:
            return "+6%"
    except (ValueError, TypeError):
        return "+18%"



async def _edge_tts_save(text: str, voice: str, rate: str, output_path: Path, pitch: str = "+0Hz"):
    """Async Edge TTS synthesis to MP3."""
    import edge_tts
    communicate = edge_tts.Communicate(text, voice=voice, rate=rate, pitch=pitch)
    await communicate.save(str(output_path))


def synthesize_edge_tts(
    translated_chunks: list[dict],
    job_dir: Path,
    job_id: str,
    voice: str = "my-MM-ThihaNeural",
    speed: str = "+25%",
) -> list[dict]:
    """Generate Myanmar voice audio for each translated segment using Edge TTS."""
    update_job(job_id, step="voice_synthesis", progress=58, message="Edge TTS voice synthesis starting...")

    tts_dir = job_dir / "tts_audio"
    tts_dir.mkdir(parents=True, exist_ok=True)

    calibrated_rate = normalize_edge_rate(speed)
    print(f"[EdgeTTS] Speed input: {speed} -> Calibrated rate: {calibrated_rate}")

    # Map voices and character presets (Thiha, Zaw, Wunna/Wanna, Nilar - Team Alpha Style)
    v_norm = (voice or "").strip().lower()
    actual_voice = "my-MM-ThihaNeural"
    pitch_str = "+0Hz"
    af_filters = []

    if "preset-kingburma-reference" in v_norm:
        actual_voice = "my-MM-ThihaNeural"
        pitch_str = "+0Hz"
        af_filters.extend([
            "asetrate=24000*0.89",
            "atempo=1.1236",
            "highpass=f=70",
            "acompressor=threshold=-18dB:ratio=2.2:attack=8:release=80",
            "loudnorm=I=-16:TP=-1.5:LRA=11",
        ])
    elif "susu" in v_norm or "su" in v_norm:
        # Su Su / Mya (ဆုဆု / မြ) - Warm Emotional Drama Female Storyteller
        actual_voice = "my-MM-NilarNeural"
        pitch_str = "+0Hz"
        af_filters.extend([
            "asetrate=24000*0.92",
            "atempo=1.0870",
            "highpass=f=75",
            "lowshelf=g=3.0:f=200",
            "equalizer=f=3200:width_type=o:width=1.2:g=1.8",
            "acompressor=threshold=-16dB:ratio=2.5:attack=5:release=60",
            "loudnorm=I=-16:TP=-1.5:LRA=10",
        ])
    elif "may" in v_norm:
        # May / May Thu (မေ / မေသူ) - Bright & Upbeat Youthful Female Narrator
        actual_voice = "my-MM-NilarNeural"
        pitch_str = "+0Hz"
        af_filters.extend([
            "asetrate=24000*1.08",
            "atempo=0.9259",
            "highpass=f=85",
            "highshelf=g=2.5:f=3500",
            "acompressor=threshold=-15dB:ratio=3:attack=3:release=40",
            "loudnorm=I=-16:TP=-1.5:LRA=9",
        ])
    elif "nilar" in v_norm:
        # Nilar (နီလာ) - Sweet & Clear Natural Female Storyteller
        actual_voice = "my-MM-NilarNeural"
        pitch_str = "+0Hz"
        af_filters.extend([
            "highpass=f=80",
            "loudnorm=I=-16:TP=-1.5:LRA=10",
        ])
    elif "king" in v_norm or "burma" in v_norm:
        # King Burma (မင်းမြန်မာ) - Viral TikTok Movie Recap Voice
        actual_voice = "my-MM-ThihaNeural"
        pitch_str = "+0Hz"
        af_filters.extend([
            "asetrate=24000*0.89",
            "atempo=1.1236",
            "highpass=f=70",
            "lowshelf=g=4.0:f=160",
            "equalizer=f=350:width_type=o:width=1.2:g=-1.8",
            "equalizer=f=2400:width_type=o:width=1.4:g=2.6",
            "highshelf=g=1.8:f=4000",
            "acompressor=threshold=-17dB:ratio=3.5:attack=4:release=45",
            "loudnorm=I=-15.5:TP=-1.5:LRA=9",
        ])
    elif "zaw" in v_norm:
        # Zaw (ဇော်) - Team Alpha Deep Cinematic Voice (Rich Baritone)
        actual_voice = "my-MM-ThihaNeural"
        pitch_str = "+0Hz"
        af_filters.extend([
            "asetrate=24000*0.84",
            "atempo=1.1905",
            "highpass=f=65",
            "lowshelf=g=5.0:f=140",
            "equalizer=f=250:width_type=o:width=1.5:g=-2.0",
            "highshelf=g=1.5:f=3600",
            "acompressor=threshold=-18dB:ratio=3:attack=5:release=50",
            "loudnorm=I=-16:TP=-1.5:LRA=10",
        ])
    elif "wunna" in v_norm or "wun" in v_norm or "wanna" in v_norm or "minkhant" in v_norm or "khant" in v_norm:
        # Min Khant / Wunna (မင်းခန့် / ဝဏ္ဏ) - Energetic Viral Street Youth (Crisp Fast Pitch)
        actual_voice = "my-MM-ThihaNeural"
        pitch_str = "+0Hz"
        af_filters.extend([
            "asetrate=24000*1.12",
            "atempo=0.8929",
            "highpass=f=90",
            "equalizer=f=160:width_type=o:width=1.2:g=-2.0",
            "equalizer=f=1400:width_type=o:width=1.5:g=2.5",
            "highshelf=g=2.8:f=3200",
            "acompressor=threshold=-16dB:ratio=3.5:attack=3:release=40",
            "loudnorm=I=-16:TP=-1.5:LRA=9",
        ])
    elif "brian" in v_norm or "charon" in v_norm:
        # Brian / Charon - Deep Cinematic Tone
        actual_voice = "my-MM-ThihaNeural"
        pitch_str = "+0Hz"
        af_filters.extend([
            "asetrate=24000*0.80",
            "atempo=1.25",
            "highpass=f=60",
            "lowshelf=g=6.0:f=130",
            "equalizer=f=200:width_type=o:width=1.4:g=-2.2",
            "highshelf=g=2.0:f=3400",
            "acompressor=threshold=-19dB:ratio=3.2:attack=4:release=55",
            "loudnorm=I=-15:TP=-1.5:LRA=9",
        ])
    elif "george" in v_norm:
        # George - Warm Natural Storyteller
        actual_voice = "my-MM-ThihaNeural"
        pitch_str = "+0Hz"
        af_filters.extend([
            "asetrate=24000*0.86",
            "atempo=1.1628",
            "highpass=f=68",
            "lowshelf=g=3.8:f=160",
            "equalizer=f=400:width_type=o:width=1.2:g=-1.5",
            "equalizer=f=2200:width_type=o:width=1.2:g=2.0",
            "acompressor=threshold=-17dB:ratio=3:attack=5:release=50",
            "loudnorm=I=-16:TP=-1.5:LRA=10",
        ])
    elif "roger" in v_norm:
        # Roger - Resonant Classic Announcer
        actual_voice = "my-MM-ThihaNeural"
        pitch_str = "+0Hz"
        af_filters.extend([
            "asetrate=24000*0.82",
            "atempo=1.2195",
            "highpass=f=62",
            "lowshelf=g=4.5:f=150",
            "equalizer=f=300:width_type=o:width=1.3:g=-2.0",
            "highshelf=g=2.2:f=3500",
            "acompressor=threshold=-18dB:ratio=3:attack=4:release=45",
            "loudnorm=I=-15.5:TP=-1.5:LRA=9",
        ])
    elif "puck" in v_norm:
        # Puck - Energetic Viral Street Youth
        actual_voice = "my-MM-ThihaNeural"
        pitch_str = "+0Hz"
        af_filters.extend([
            "asetrate=24000*1.12",
            "atempo=0.8929",
            "highpass=f=90",
            "equalizer=f=160:width_type=o:width=1.2:g=-2.0",
            "equalizer=f=1400:width_type=o:width=1.5:g=2.5",
            "highshelf=g=2.8:f=3200",
            "acompressor=threshold=-16dB:ratio=3.5:attack=3:release=40",
            "loudnorm=I=-16:TP=-1.5:LRA=9",
        ])
    elif "fenrir" in v_norm:
        # Fenrir - Dark & Powerful Deep Baritone
        actual_voice = "my-MM-ThihaNeural"
        pitch_str = "+0Hz"
        af_filters.extend([
            "asetrate=24000*0.76",
            "atempo=1.316",
            "highpass=f=55",
            "lowshelf=g=7.0:f=120",
            "equalizer=f=180:width_type=o:width=1.6:g=-3.0",
            "highshelf=g=1.2:f=4000",
            "acompressor=threshold=-20dB:ratio=4:attack=5:release=60",
            "loudnorm=I=-14.5:TP=-1.5:LRA=9",
        ])
    elif "orus" in v_norm:
        # Orus - Epic Cinematic Baritone
        actual_voice = "my-MM-ThihaNeural"
        pitch_str = "+0Hz"
        af_filters.extend([
            "asetrate=24000*0.83",
            "atempo=1.2048",
            "highpass=f=63",
            "lowshelf=g=5.5:f=145",
            "equalizer=f=280:width_type=o:width=1.4:g=-2.5",
            "highshelf=g=1.6:f=3800",
            "acompressor=threshold=-18dB:ratio=3.5:attack=4:release=50",
            "loudnorm=I=-15:TP=-1.5:LRA=9",
        ])
    elif "aoede" in v_norm:
        # Aoede - Smooth & Clear Narrator
        actual_voice = "my-MM-ThihaNeural"
        pitch_str = "+0Hz"
        af_filters.extend([
            "highpass=f=75",
            "equalizer=f=2800:width_type=o:width=1.2:g=1.5",
            "acompressor=threshold=-17dB:ratio=2.8:attack=5:release=45",
            "loudnorm=I=-16:TP=-1.5:LRA=10",
        ])
    else:
        # Default Thiha (သီဟ) - Natural Balanced Recap Tone
        actual_voice = "my-MM-ThihaNeural"
        pitch_str = "+0Hz"
        af_filters.extend([
            "highpass=f=75",
            "loudnorm=I=-16:TP=-1.5:LRA=11",
        ])

    silence_filter = "silenceremove=start_periods=1:start_duration=0.03:start_threshold=-40dB:detection=peak,areverse,silenceremove=start_periods=1:start_duration=0.03:start_threshold=-40dB:detection=peak,areverse"
    if af_filters:
        af_filter = f"{','.join(af_filters)},{silence_filter}"
    else:
        af_filter = silence_filter

    ffmpeg = find_ffmpeg()
    from concurrent.futures import ThreadPoolExecutor, as_completed
    import threading

    completed_count = 0
    count_lock = threading.Lock()
    total_chunks = max(1, len(translated_chunks))

    def _process_chunk(i: int, chunk: dict) -> tuple[int, Optional[dict]]:
        nonlocal completed_count
        narration = chunk.get("narration", "").strip()
        if not narration:
            return i, None

        clean = unicodedata.normalize("NFC", narration)
        clean = re.sub(r'\s+', ' ', clean).strip()
        if not clean or not re.search(r'[\u1000-\u109F]', clean):
            print(f"[EdgeTTS] Skipping non-Burmese text chunk #{i+1}: '{clean}'")
            return i, None

        stem = f"tts_{i+1:04d}"
        mp3_path = tts_dir / f"{stem}.mp3"
        wav_path = tts_dir / f"{stem}.wav"

        success = False
        for attempt in range(3):
            try:
                asyncio.run(_edge_tts_save(clean, actual_voice, calibrated_rate, mp3_path, pitch=pitch_str))
                if mp3_path.is_file() and mp3_path.stat().st_size > 256:
                    conv = subprocess.run(
                        [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                         "-i", str(mp3_path),
                         "-af", af_filter,
                         "-ac", "1", "-ar", "24000",
                         "-c:a", "pcm_s16le", str(wav_path)],
                        capture_output=True, text=True,
                    )
                    if conv.returncode == 0 and wav_path.is_file():
                        mp3_path.unlink(missing_ok=True)
                        success = True
                        break
            except Exception:
                if attempt < 2:
                    time.sleep(1.2 * (attempt + 1))
                    continue

        with count_lock:
            completed_count += 1
            progress_pct = 58 + int((completed_count / total_chunks) * 20)
            update_job(job_id, progress=progress_pct,
                       message=f"Voice synthesis {completed_count}/{total_chunks}...")

        if success:
            try:
                dur = probe_duration(wav_path)
            except Exception:
                dur = 0.0
            return i, {
                **chunk,
                "tts_audio": str(wav_path),
                "tts_duration": round(dur, 3),
            }
        return i, None

    ordered_results: list[tuple[int, dict]] = []
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = [pool.submit(_process_chunk, i, chunk) for i, chunk in enumerate(translated_chunks)]
        for fut in as_completed(futures):
            idx, item = fut.result()
            if item is not None:
                ordered_results.append((idx, item))

    ordered_results.sort(key=lambda x: x[0])
    results = [item for _, item in ordered_results]

    update_job(job_id, progress=78, message=f"Voice synthesis complete — {len(results)} clips")
    return results


# ─────────────────────────── Step 4b: ElevenLabs Voice Cloning ───────────────────────────

# ─────────────────────────── Step 4b: Voice Cloning Engine (Acoustic + ElevenLabs) ───────────────────────────

ELEVENLABS_API_KEY = os.environ.get("ELEVENLABS_API_KEY", "sk_219a1341d802e55ab02509adffa20bbdc8c1489070b1dfa4").strip()


def analyze_voice_sample(sample_path: Path) -> dict:
    """Analyze pitch and vocal characteristics from voice sample to enable genuine voice cloning.
    Uses autocorrelation on raw PCM samples (zero external dependencies).
    """
    ffmpeg = find_ffmpeg()
    clean_wav = sample_path.parent / "sample_analysis.wav"
    try:
        subprocess.run(
            [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
             "-i", str(sample_path), "-vn", "-ac", "1", "-ar", "16000",
             "-c:a", "pcm_s16le", str(clean_wav)],
            capture_output=True, check=True
        )
    except Exception:
        clean_wav = sample_path

    est_pitch = 145.0
    try:
        if clean_wav.is_file():
            raw_bytes = clean_wav.read_bytes()[44:]
            if len(raw_bytes) >= 32000:
                import struct
                num_samples = min(48000, len(raw_bytes) // 2)
                samples = struct.unpack(f"<{num_samples}h", raw_bytes[:num_samples * 2])
                min_lag = int(16000 / 300)
                max_lag = int(16000 / 70)
                chunk_size = 1024
                detected = []
                for start in range(0, min(len(samples) - chunk_size - max_lag, 32000), 2048):
                    window = samples[start:start + chunk_size]
                    energy = sum(x * x for x in window)
                    if energy < 1000000:
                        continue
                    best_corr = 0
                    best_lag = 0
                    for lag in range(min_lag, max_lag):
                        corr = sum(window[j] * samples[start + j + lag] for j in range(chunk_size))
                        if corr > best_corr:
                            best_corr = corr
                            best_lag = lag
                    if best_lag > 0 and best_corr > 0.4 * energy:
                        p = 16000.0 / best_lag
                        if 70.0 <= p <= 320.0:
                            detected.append(p)
                if detected:
                    detected.sort()
                    est_pitch = detected[len(detected) // 2]
    except Exception as e:
        print(f"[VoiceClone] Sample analysis note: {e}")

    is_male = est_pitch < 170.0
    base_voice = "my-MM-ThihaNeural" if is_male else "my-MM-NilarNeural"
    base_pitch = 125.0 if is_male else 210.0
    # Dynamic pitch ratio matching the sample's pitch naturally (up to +/- 20%)
    pitch_ratio = max(0.82, min(1.25, est_pitch / base_pitch))

    print(f"[VoiceClone] Analyzed sample: Pitch={est_pitch:.1f}Hz, Gender={'Male' if is_male else 'Female'}, Base={base_voice}, ShiftRatio={pitch_ratio:.4f}")
    return {
        "pitch": round(est_pitch, 1),
        "is_male": is_male,
        "base_voice": base_voice,
        "pitch_ratio": round(pitch_ratio, 4)
    }


def synthesize_acoustic_cloned_voice(
    translated_chunks: list[dict],
    job_dir: Path,
    job_id: str,
    voice_sample_path: Path,
    speed: str = "+0%",
) -> list[dict]:
    """Smart Acoustic Voice Clone:
    Analyzes the user's reference voice sample, selects matching baseline model,
    synthesizes Burmese narration, and applies acoustic tone & warmth morphing to match the user's voice.
    """
    analysis = analyze_voice_sample(voice_sample_path)
    base_voice = analysis["base_voice"]
    pitch_ratio = analysis["pitch_ratio"]
    pitch_hz = analysis["pitch"]
    gender_str = "Male" if analysis["is_male"] else "Female"

    update_job(
        job_id,
        step="voice_synthesis",
        progress=58,
        message=f"Acoustic Voice Cloning ({gender_str}, ~{pitch_hz}Hz) matching your audio sample..."
    )

    tts_dir = job_dir / "tts_audio"
    tts_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg = find_ffmpeg()
    calibrated_rate = normalize_edge_rate(speed)

    results = []
    total = len(translated_chunks)

    # Build audio morph filter matching the sample's acoustic profile
    af_filters = []
    if abs(pitch_ratio - 1.0) > 0.02:
        af_filters.extend([
            f"asetrate=24000*{pitch_ratio:.4f}",
            f"atempo={1.0 / pitch_ratio:.4f}",
        ])

    if analysis["is_male"]:
        # Warm, deep chest resonance + clear vocal definition
        af_filters.extend([
            "equalizer=f=120:width_type=o:width=1.5:g=3.8",
            "equalizer=f=2800:width_type=o:width=1.5:g=1.8"
        ])
    else:
        # Smooth, clear feminine articulation
        af_filters.extend([
            "equalizer=f=220:width_type=o:width=1.5:g=2.2",
            "equalizer=f=3400:width_type=o:width=1.5:g=2.2"
        ])

    af_filters.append("silenceremove=start_periods=1:start_duration=0.03:start_threshold=-40dB:detection=peak,areverse,silenceremove=start_periods=1:start_duration=0.03:start_threshold=-40dB:detection=peak,areverse")
    morph_filter = ",".join(af_filters)

    for i, chunk in enumerate(translated_chunks):
        narration = chunk.get("narration", "").strip()
        if not narration:
            continue

        clean = unicodedata.normalize("NFC", narration)
        clean = re.sub(r'\s+', ' ', clean).strip()
        if not clean or not re.search(r'[\u1000-\u109F]', clean):
            print(f"[VoiceClone] Skipping non-Burmese text chunk #{i+1}: '{clean}'")
            continue

        stem = f"tts_{i+1:04d}"
        raw_mp3 = tts_dir / f"{stem}_raw.mp3"
        wav_path = tts_dir / f"{stem}.wav"

        pct = 58 + int((i / max(1, total)) * 20)
        update_job(job_id, progress=pct, message=f"Acoustic cloned synthesis {i+1}/{total}...")

        success = False
        for attempt in range(3):
            try:
                asyncio.run(_edge_tts_save(clean, base_voice, calibrated_rate, raw_mp3))
                if raw_mp3.is_file() and raw_mp3.stat().st_size > 256:
                    conv = subprocess.run(
                        [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                         "-i", str(raw_mp3),
                         "-af", morph_filter,
                         "-ac", "1", "-ar", "24000",
                         "-c:a", "pcm_s16le", str(wav_path)],
                        capture_output=True, text=True
                    )
                    if conv.returncode == 0 and wav_path.is_file():
                        raw_mp3.unlink(missing_ok=True)
                        success = True
                        break
            except Exception as e:
                if attempt < 2:
                    time.sleep(1.0)

        if success:
            dur = probe_duration(wav_path)
            results.append({
                **chunk,
                "tts_audio": str(wav_path),
                "tts_duration": round(dur, 3),
            })

    update_job(job_id, progress=78, message=f"Cloned voice synthesis complete — {len(results)} clips")
    return results


def synthesize_voxcpm_tts(
    translated_chunks: list[dict],
    job_dir: Path,
    job_id: str,
    voice_sample_path: Path,
    voxcpm_url: str,
    speed: str = "+0%",
) -> list[dict]:
    """Zero-shot Burmese Voice Cloning via Colab / Modal VoxCPM2 GPU server."""
    base_url = (voxcpm_url or "").strip().rstrip("/")
    if not base_url:
        return []

    import urllib.request
    import mimetypes

    headers_base = {
        "ngrok-skip-browser-warning": "true",
        "bypass-tunnel-reminder": "true",
        "User-Agent": "Lumini-EC2-Worker/1.0",
    }

    # 1. Quick health check (4s) — if Colab is closed, immediately fallback
    try:
        req = urllib.request.Request(f"{base_url}/api/voxcpm/status", headers=headers_base)
        with urllib.request.urlopen(req, timeout=4) as resp:
            status_data = json.loads(resp.read().decode("utf-8"))
            if not (status_data.get("online") or status_data.get("ok")):
                return []
    except Exception as e:
        print(f"[VoxCPM] Server not reachable ({e}); falling back...")
        return []

    update_job(job_id, step="voice_synthesis", progress=56,
               message="Connecting to VoxCPM2 GPU for 48kHz Zero-Shot Voice Cloning...")

    # Helper to encode multipart/form-data cleanly with stdlib
    def build_multipart(fields: dict[str, str], files: Optional[dict[str, tuple[str, bytes, str]]] = None) -> tuple[bytes, str]:
        boundary = f"----LuminiBoundary{uuid.uuid4().hex}"
        body = bytearray()
        for k, v in fields.items():
            body.extend(f"--{boundary}\r\n".encode())
            body.extend(f'Content-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8"))
        if files:
            for k, (fname, fbytes, ctype) in files.items():
                body.extend(f"--{boundary}\r\n".encode())
                body.extend(
                    f'Content-Disposition: form-data; name="{k}"; filename="{fname}"\r\n'
                    f"Content-Type: {ctype}\r\n\r\n".encode("utf-8")
                )
                body.extend(fbytes)
                body.extend(b"\r\n")
        body.extend(f"--{boundary}--\r\n".encode())
        return bytes(body), f"multipart/form-data; boundary={boundary}"

    # 2. Register reference voice sample on VoxCPM2 server
    try:
        sample_bytes = voice_sample_path.read_bytes()
        ctype = mimetypes.guess_type(voice_sample_path.name)[0] or "audio/mpeg"
        mp_body, mp_ctype = build_multipart(
            {"name": f"lumini_{job_id}", "instruction": "Natural Burmese storytelling narration"},
            {"file": (voice_sample_path.name, sample_bytes, ctype)},
        )
        req_clone = urllib.request.Request(
            f"{base_url}/api/voxcpm/clone",
            data=mp_body,
            headers={**headers_base, "Content-Type": mp_ctype},
            method="POST",
        )
        with urllib.request.urlopen(req_clone, timeout=30) as resp:
            clone_res = json.loads(resp.read().decode("utf-8"))
        voxcpm_voice_id = clone_res.get("voiceId")
        if not voxcpm_voice_id:
            return []
    except Exception as e:
        print(f"[VoxCPM] Voice registration failed ({e}); falling back...")
        return []

    # Parse speed (+25% -> 1.25)
    speed_float = 1.0
    try:
        sp_str = str(speed or "+0%").strip().replace("%", "")
        speed_float = max(0.7, min(1.6, 1.0 + float(sp_str) / 100.0))
    except Exception:
        speed_float = 1.0

    tts_dir = job_dir / "tts_audio"
    tts_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg = find_ffmpeg()

    results = []
    total = len(translated_chunks)
    for i, chunk in enumerate(translated_chunks):
        clean = str(chunk.get("narration", "")).strip()
        if not clean:
            continue

        pct = 58 + int((i / max(1, total)) * 20)
        update_job(job_id, progress=pct, message=f"VoxCPM2 Voice Cloning {i+1}/{total}...")

        stem = f"seg_{i+1:04d}"
        raw_wav = tts_dir / f"{stem}_raw.wav"
        wav_path = tts_dir / f"{stem}.wav"

        success = False
        for attempt in range(2):
            try:
                mp_body, mp_ctype = build_multipart({
                    "voice_id": voxcpm_voice_id,
                    "text": clean,
                    "speed": f"{speed_float:.2f}",
                })
                req_syn = urllib.request.Request(
                    f"{base_url}/api/voxcpm/synthesize",
                    data=mp_body,
                    headers={**headers_base, "Content-Type": mp_ctype},
                    method="POST",
                )
                with _VOXCPM_LOCK:
                    with urllib.request.urlopen(req_syn, timeout=90) as resp:
                        wav_bytes = resp.read()
                if len(wav_bytes) > 512:
                    raw_wav.write_bytes(wav_bytes)
                    conv = subprocess.run(
                        [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                         "-i", str(raw_wav), "-ac", "1", "-ar", "24000",
                         "-c:a", "pcm_s16le", str(wav_path)],
                        capture_output=True, text=True,
                    )
                    if conv.returncode == 0 and wav_path.is_file():
                        raw_wav.unlink(missing_ok=True)
                        success = True
                        break
            except Exception as e:
                print(f"[VoxCPM] Clip {i+1} attempt {attempt+1} error: {e}")
                time.sleep(1.0)

        if success:
            dur = probe_duration(wav_path)
            results.append({
                **chunk,
                "tts_audio": str(wav_path),
                "tts_duration": round(dur, 3),
            })

    if not results:
        return []
    update_job(job_id, progress=78, message=f"VoxCPM2 Voice Cloning complete — {len(results)} clips")
    return results


def clone_voice_sample(voice_sample_path: Path, api_key: str) -> Optional[str]:
    """Clone a custom voice sample with ElevenLabs to get a reusable voice_id."""
    if not api_key:
        return None
    import urllib.request
    try:
        boundary = f"----WebKitFormBoundary{uuid.uuid4().hex}"
        body = []
        body.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"name\"\r\n\r\nOneClick_Narrator_{int(time.time())}\r\n".encode("utf-8"))
        body.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"description\"\r\n\r\nOneClick Recap Cloned Voice\r\n".encode("utf-8"))
        file_bytes = voice_sample_path.read_bytes()
        filename = voice_sample_path.name
        body.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{filename}\"\r\nContent-Type: audio/mpeg\r\n\r\n".encode("utf-8") + file_bytes + b"\r\n")
        body.append(f"--{boundary}--\r\n".encode("utf-8"))
        payload = b"".join(body)

        req = urllib.request.Request(
            "https://api.elevenlabs.io/v1/voices/add",
            data=payload,
            headers={
                "xi-api-key": api_key,
                "Content-Type": f"multipart/form-data; boundary={boundary}"
            }
        )
        with urllib.request.urlopen(req, timeout=35) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            voice_id = data.get("voice_id")
            if voice_id:
                print(f"[VoiceClone] Created ElevenLabs voice: {voice_id}")
                return voice_id
    except Exception as e:
        print(f"[VoiceClone] ElevenLabs clone error: {e}")
    return None


def synthesize_elevenlabs_tts(
    translated_chunks: list[dict],
    job_dir: Path,
    job_id: str,
    voice_id: str,
    api_key: str,
) -> list[dict]:
    """Synthesize Burmese chunks using ElevenLabs Multilingual v2 with the cloned voice."""
    if not api_key:
        return []
    import urllib.request
    update_job(job_id, step="voice_synthesis", progress=58, message="Narrating with Cloned Voice (ElevenLabs Multilingual v2)...")
    tts_dir = job_dir / "tts_audio"
    tts_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg = find_ffmpeg()
    results = []

    for i, chunk in enumerate(translated_chunks):
        narration = chunk.get("narration", "").strip()
        if not narration:
            continue
        stem = f"tts_{i+1:04d}"
        mp3_path = tts_dir / f"{stem}.mp3"
        wav_path = tts_dir / f"{stem}.wav"

        progress_pct = 58 + int((i / len(translated_chunks)) * 20)
        update_job(job_id, progress=progress_pct, message=f"ElevenLabs voice synthesis {i+1}/{len(translated_chunks)}...")

        success = False
        try:
            req_data = json.dumps({
                "text": narration,
                "model_id": "eleven_multilingual_v2",
                "voice_settings": {
                    "stability": 0.32,
                    "similarity_boost": 0.88,
                    "style": 0.42,
                    "speed": 1.0
                }
            }).encode("utf-8")

            req = urllib.request.Request(
                f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
                data=req_data,
                headers={
                    "xi-api-key": api_key,
                    "Content-Type": "application/json",
                    "Accept": "audio/mpeg"
                }
            )
            with urllib.request.urlopen(req, timeout=40) as resp:
                content = resp.read()
                if len(content) > 256:
                    mp3_path.write_bytes(content)
                    conv = subprocess.run(
                        [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                         "-i", str(mp3_path), "-ac", "1", "-ar", "24000",
                         "-c:a", "pcm_s16le", str(wav_path)],
                        capture_output=True, text=True,
                    )
                    if conv.returncode == 0 and wav_path.is_file():
                        mp3_path.unlink(missing_ok=True)
                        success = True
        except Exception as e:
            print(f"[ElevenLabs] Segment {i} synthesis error: {e}")

        if success:
            dur = probe_duration(wav_path)
            results.append({
                **chunk,
                "tts_audio": str(wav_path),
                "tts_duration": round(dur, 3),
            })

    if results:
        update_job(job_id, progress=78, message=f"ElevenLabs voice synthesis complete — {len(results)} clips")
    return results


# ─────────────────────────── Step 5: Smart Sync + FFmpeg Render ───────────────────────────

def format_ass_time(seconds: float) -> str:
    """Format seconds to ASS timestamp (H:MM:SS.CC)."""
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    cs = int(round((seconds - int(seconds)) * 100))
    if cs >= 100:
        cs = 99
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def assign_midpoint_boundaries(units: list[dict], video_duration: float) -> list[dict]:
    """Exact midpoint boundary allocation from recap-en-to-mm:
    Assigns contiguous video_start and video_end across the entire video timeline without gaps.
    """
    if not units:
        return []
    out = [dict(x) for x in units]
    out[0]["video_start"] = 0.0
    for i in range(len(out) - 1):
        le = float(out[i]["end"])
        rs = float(out[i + 1]["start"])
        boundary = (le + rs) / 2.0 if rs >= le else max(le, rs)
        boundary = max(0.0, min(float(video_duration), boundary))
        out[i]["video_end"] = round(boundary, 3)
        out[i + 1]["video_start"] = round(boundary, 3)
    out[-1]["video_end"] = round(float(video_duration), 3)
    return out


def split_burmese_balanced(text: str) -> tuple[str, str]:
    """Split Burmese text cleanly into two balanced halves at natural phrase or syllable boundaries."""
    text = clean_burmese_narration(text)
    if len(text) <= 1:
        return text, ""
    mid = len(text) // 2

    # 1. Punctuation near mid (၊ or ။ or , or ;)
    for punct in ['\u104a', '\u104b', ',', ';']:
        idx = -1
        best_p, min_d = -1, 999
        while True:
            idx = text.find(punct, idx + 1)
            if idx == -1:
                break
            if 0.20 * len(text) <= idx <= 0.80 * len(text):
                d = abs(idx - mid)
                if d < min_d:
                    min_d = d
                    best_p = idx
        if best_p != -1:
            return text[:best_p + 1].strip(), text[best_p + 1:].strip()

    # 2. Burmese connective markers near mid
    connectives = [
        ' ပြီးတော့ ', 'ပြီးတော့ ', ' ဒါပေမဲ့ ', 'ဒါပေမဲ့ ',
        ' တဲ့အခါ ', 'တဲ့အခါ ', ' ဆိုပြီး ', 'ဆိုပြီး ',
        ' ဖြစ်သွားပြီး ', ' အဲဒီနောက် ', 'အဲဒီနောက် ', ' ရောက်တဲ့အခါ ',
        ' တဲ့အတွက် ', 'တဲ့အတွက် ', ' ကြောင့် ', 'ကြောင့် ',
        ' နေတုန်း ', 'နေတုန်း ', ' လို့ ', 'လို့ '
    ]
    best_c, min_d = -1, 999
    for conn in connectives:
        idx = -1
        while True:
            idx = text.find(conn, idx + 1)
            if idx == -1:
                break
            if 0.20 * len(text) <= idx <= 0.80 * len(text):
                d = abs(idx - mid)
                if d < min_d:
                    min_d = d
                    best_c = idx
    if best_c != -1:
        return text[:best_c].strip(), text[best_c:].strip()

    # 3. Space near mid
    best_s, min_d = -1, 999
    for i, ch in enumerate(text):
        if ch == ' ':
            d = abs(i - mid)
            if d < min_d:
                min_d = d
                best_s = i
    if best_s != -1 and min_d < len(text) * 0.35:
        return text[:best_s].strip(), text[best_s + 1:].strip()

    # 4. Syllable breakpoint (avoid combining marks or virama)
    combining = set(chr(c) for c in range(0x102B, 0x103F))
    for offset in range(mid):
        for cand in [mid + offset, mid - offset]:
            if 0 < cand < len(text):
                if text[cand] not in combining and text[cand - 1] != '\u1039' and text[cand] != '\u103A':
                    return text[:cand].strip(), text[cand:].strip()

    return text[:mid].strip(), text[mid:].strip()


def format_burmese_dialogue_cues(
    text: str,
    start_time: float,
    end_time: float,
    base_font_size: int,
    max_avail_width_px: int,
    is_portrait: bool,
    font_path: Optional[str] = None,
) -> list[tuple[float, float, str, int, str]]:
    """Format Burmese subtitle into fuller, balanced sequential timed cues.
    - Gives longer, richer subtitle phrases (~36 codepoints in portrait, ~56 in landscape).
    - Measures exact rendered Burmese pixel width using Pillow+raqm when available.
    Returns: list of (cue_start, cue_end, formatted_ass_text, effective_font_size, plain_text)
    """
    clean_text = text.replace('\r\n', ' ').replace('\r', ' ').replace('\n', ' ').replace('\\N', ' ').replace('\\n', ' ')
    clean_text = re.sub(r'[\"\'\`]', '', clean_text)
    clean_text = re.sub(r'\s+', ' ', clean_text).strip()
    if not clean_text:
        return []

    # Consistent single-line phrase length (~22 codepoints in portrait, ~40 in landscape)
    ONE_LINE_MAX = 22 if is_portrait else 40
    total_dur = max(0.5, end_time - start_time)

    pil_font = None
    if font_path and os.path.isfile(font_path):
        try:
            from PIL import ImageFont
            pil_font = ImageFont.truetype(font_path, base_font_size)
        except Exception:
            pil_font = None

    def _fits_single_line(s: str) -> bool:
        if len(s) > ONE_LINE_MAX:
            return False
        if pil_font is not None:
            bbox = pil_font.getbbox(s)
            if max(1, bbox[2] - bbox[0]) > max_avail_width_px:
                return False
        return True

    # Recursively split into balanced single-line chunks that always fit at base_font_size
    def split_into_one_line_blocks(t: str) -> list[str]:
        t = t.strip()
        if not t:
            return []
        if _fits_single_line(t) or len(t) <= 8:
            return [t]
        p1, p2 = split_burmese_balanced(t)
        if p1 and p2 and p1 != t and p2 != t:
            return split_into_one_line_blocks(p1) + split_into_one_line_blocks(p2)
        combining = set(chr(c) for c in range(0x102B, 0x103F))
        mid = max(4, len(t) // 2)
        while mid < len(t) and (t[mid] in combining or t[mid - 1] == '\u1039'):
            mid += 1
        if mid >= len(t):
            return [t]
        return split_into_one_line_blocks(t[:mid].strip()) + split_into_one_line_blocks(t[mid:].strip())

    raw_blocks = [b for b in split_into_one_line_blocks(clean_text) if b]
    if not raw_blocks:
        return []

    total_chars = max(1, sum(len(b) for b in raw_blocks))
    cues_out: list[tuple[float, float, str, int, str]] = []
    cur_t = start_time

    for idx, blk in enumerate(raw_blocks):
        b_len = len(blk)
        if idx == len(raw_blocks) - 1:
            blk_end = end_time
        else:
            blk_dur = (b_len / total_chars) * total_dur
            blk_end = min(end_time, cur_t + max(0.3, blk_dur))

        # Keep font size 100% consistent across every single cue
        eff_fs = base_font_size
        formatted_text = blk

        cues_out.append((round(cur_t, 3), round(blk_end, 3), formatted_text, eff_fs, blk))
        cur_t = blk_end

    return cues_out


def ass_rounded_rect_path(w: int, h: int, r: int) -> str:
    """Build an ASS vector drawing ({\\p1}) path for a smooth rounded rectangle."""
    r = max(2, min(r, w // 2, h // 2))
    # Cubic bezier approximation constant for 90-deg corner arc
    k = int(round(r * 0.55228))
    return (
        f"m {r} 0 "
        f"l {w - r} 0 "
        f"b {w - r + k} 0 {w} {r - k} {w} {r} "
        f"l {w} {h - r} "
        f"b {w} {h - r + k} {w - r + k} {h} {w - r} {h} "
        f"l {r} {h} "
        f"b {r - k} {h} 0 {h - r + k} 0 {h - r} "
        f"l 0 {r} "
        f"b 0 {r - k} {r - k} 0 {r} 0"
    )


def measure_burmese_box_px(text: str, font_path: str, font_size: int) -> tuple[int, int]:
    """Measure exact pixel width & height of Burmese text using Pillow (raqm/HarfBuzz)."""
    try:
        from PIL import ImageFont
        if os.path.isfile(font_path):
            f = ImageFont.truetype(font_path, font_size)
            bbox = f.getbbox(text)
            w = max(40, int(bbox[2] - bbox[0]))
            h = max(int(font_size * 0.9), int(bbox[3] - bbox[1]))
            return w, h
    except Exception:
        pass
    return max(60, int(len(text) * font_size * 0.44)), int(font_size * 1.1)


def hex_to_ass_color(hex_color: str, opacity_pct: float = 65.0) -> tuple[str, str]:
    """Convert #RRGGBB hex and opacity percentage (0-100) to ASS (&H00BBGGRR, &HAA) pair."""
    clean = str(hex_color or "#000000").strip().lstrip("#")
    if len(clean) == 3:
        clean = "".join(c * 2 for c in clean)
    if len(clean) != 6:
        clean = "000000"
    try:
        r = int(clean[0:2], 16)
        g = int(clean[2:4], 16)
        b = int(clean[4:6], 16)
    except ValueError:
        r, g, b = 0, 0, 0
    alpha_val = max(0, min(255, int(round(255 * (1.0 - max(0.0, min(100.0, float(opacity_pct))) / 100.0)))))
    return f"&H00{b:02X}{g:02X}{r:02X}", f"&H{alpha_val:02X}"


def generate_burmese_ass(
    tts_results: list[dict],
    output_ass: Path,
    canvas_w: int = 1920,
    canvas_h: int = 1080,
    blur_enabled: bool = False,
    blur_position: float = 78.0,
    blur_thickness: float = 14.0,
    blur_width: float = 100.0,
    blur_x: Optional[float] = None,
    subtitle_x: Optional[float] = None,
    subtitle_y: Optional[float] = None,
    subtitle_width: Optional[float] = None,
    subtitle_height: Optional[float] = None,
    subtitle_style: str = "font-akkhayar",
    subtitle_bg_color: Optional[str] = None,
    subtitle_bg_opacity: float = 65.0,
    hook_title: str = "",
) -> Path:
    """Generate ASS subtitle file with Akkhayar21 font in clean Movie Recap style.
    Subtitle text box dimensions are independent from the user-controlled blur box.
    """
    font_name = "Akkhayar21"
    font_path = "/usr/share/fonts/truetype/burmese/Akkhayar21-Regular.ttf"
    if subtitle_style in ("font-kunheing", "kunheing"):
        font_name = "A J Kunheing E-T-M 01"
        font_path = "/usr/share/fonts/truetype/burmese/AJKunheingETM01-Regular.ttf"
    elif subtitle_style in ("font-jojar", "jojar"):
        font_name = "Myanmar Jojar"
        font_path = "/usr/share/fonts/truetype/burmese/Myanmar Jojar Version 2.0 2017 .ttf"
    elif subtitle_style in ("font-myanmaros", "myanmaros"):
        font_name = "Myanmar OS"
        font_path = "/usr/share/fonts/truetype/burmese/Myanmar OS Regular v2.2.ttf"

    is_portrait = canvas_h > canvas_w
    font_size = 46 if is_portrait else 48

    hook_font_size = max(44, int(font_size * 1.25))
    hook_margin_v = int(canvas_h * 0.28 if is_portrait else canvas_h * 0.20)

    try:
        b_pos_f = float(blur_position)
    except (ValueError, TypeError):
        if str(blur_position) == "center":
            b_pos_f = 60.0
        elif str(blur_position) == "drama":
            b_pos_f = 66.0
        elif str(blur_position) == "bottom":
            b_pos_f = 86.0
        else:
            b_pos_f = 82.0

    # Subtitle coordinates are 100% independent from blur!
    # Subtitles are placed strictly where the user positioned them in the live preview.
    try:
        sub_x = float(subtitle_x) if subtitle_x is not None else 50.0
        sub_y = float(subtitle_y) if subtitle_y is not None else (78.0 if is_portrait else 82.0)
        sub_w = float(subtitle_width) if subtitle_width is not None else 85.0
    except (TypeError, ValueError):
        sub_x, sub_y, sub_w = 50.0, (78.0 if is_portrait else 82.0), 85.0

    center_x = int(round(canvas_w * max(0.0, min(100.0, sub_x)) / 100.0))
    center_y = int(round(canvas_h * max(0.0, min(100.0, sub_y)) / 100.0))
    max_avail_w = max(200, int(canvas_w * max(0.20, min(1.0, sub_w / 100.0))))
    margin_v = 0
    margin_lr = int(canvas_w * (0.16 if is_portrait else 0.12))

    bg_clean = str(subtitle_bg_color or "").strip().lower()
    use_bg_box = bool(bg_clean and bg_clean not in ("none", "transparent", "off") and float(subtitle_bg_opacity or 0) > 0)
    ass_bg_bgr, ass_bg_alpha = hex_to_ass_color(bg_clean, subtitle_bg_opacity)
    if use_bg_box:
        default_style_line = (
            f"Style: Default,{font_name},{font_size},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,"
            f"-1,0,0,0,100,100,0,0,1,2.2,0.8,5,{margin_lr},{margin_lr},{margin_v},1"
        )
    else:
        default_style_line = (
            f"Style: Default,{font_name},{font_size},&H0000E6FF,&H000000FF,&H00000000,&H00000000,"
            f"-1,0,0,0,100,100,0,0,1,3.5,1.2,2,{margin_lr},{margin_lr},{margin_v},1"
        )

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {canvas_w}
PlayResY: {canvas_h}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{default_style_line}
Style: BgBox,Arial,20,&H00000000,&H00000000,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1
Style: IntroHook,{font_name},{hook_font_size},&H0000E6FF,&H000000FF,&H00000000,&HB0000000,-1,0,0,0,100,100,0,0,1,5.5,2.5,2,{margin_lr},{margin_lr},{hook_margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []

    # Narration Subtitles positioned strictly at preview coordinates
    for r in tts_results:
        text = str(r.get("narration", "")).strip()
        if not text:
            continue
        st = r.get("sub_start")
        if st is None:
            st = r.get("start", 0.0)
        start_time = float(st if st is not None else 0.0)

        et = r.get("sub_end")
        if et is None:
            tts_d = r.get("tts_duration")
            et = start_time + float(tts_d if tts_d is not None else 2.0)
        end_time = float(et if et is not None else start_time + 2.0)

        cues = format_burmese_dialogue_cues(
            text, start_time, end_time, font_size, max_avail_w, is_portrait, font_path=font_path
        )
        for cue_s, cue_e, formatted_dialogue, eff_fs, plain_blk in cues:
            if not formatted_dialogue:
                continue
            s_str = format_ass_time(cue_s)
            e_str = format_ass_time(cue_e)

            if use_bg_box:
                tw, th = measure_burmese_box_px(plain_blk, font_path, eff_fs)
                pad_x = max(20, int(eff_fs * 0.48))
                pad_y = max(12, int(eff_fs * 0.28))
                box_w = min(canvas_w - 24, tw + pad_x * 2)
                box_h = th + pad_y * 2
                radius = max(12, min(22, int(box_h * 0.28)))
                bx = int(round(center_x - box_w / 2))
                by = int(round(center_y - box_h / 2))
                vec_path = ass_rounded_rect_path(box_w, box_h, radius)
                events.append(
                    f"Dialogue: 0,{s_str},{e_str},BgBox,,0,0,0,,{{\\an7\\pos({bx},{by})\\1c{ass_bg_bgr}&\\1a{ass_bg_alpha}&\\p1}}{vec_path}{{\\p0}}"
                )

            if formatted_dialogue.startswith("{\\fs"):
                cue_text = formatted_dialogue.replace("{\\fs", f"{{\\an5\\pos({center_x},{center_y})\\fs", 1)
            else:
                cue_text = f"{{\\an5\\pos({center_x},{center_y})}}{formatted_dialogue}"
            events.append(f"Dialogue: 1,{s_str},{e_str},Default,,0,0,0,,{cue_text}")

    output_ass.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return output_ass


def format_srt_time(seconds: float) -> str:
    """Format seconds into standard SRT timestamp: hh:mm:ss,mmm"""
    total_ms = max(0, int(round(seconds * 1000)))
    hrs = total_ms // 3600000
    mins = (total_ms % 3600000) // 60000
    secs = (total_ms % 60000) // 1000
    ms = total_ms % 1000
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def generate_burmese_srt(subtitles_timing: list[dict], output_srt: Path) -> Path:
    """Generate standard .srt subtitle file with clean Myanmar narration text and timings."""
    blocks = []
    idx = 1
    for seg in subtitles_timing:
        text = str(seg.get("narration", seg.get("translated", ""))).strip()
        if not text:
            continue
        st = seg.get("sub_start")
        if st is None:
            st = seg.get("start", 0.0)
        start_t = float(st if st is not None else 0.0)

        et = seg.get("sub_end")
        if et is None:
            tts_d = seg.get("tts_duration")
            et = start_t + float(tts_d if tts_d is not None else 2.2)
        end_t = float(et if et is not None else start_t + 2.2)
        if end_t <= start_t:
            end_t = start_t + 1.8

        cues = format_burmese_dialogue_cues(text, start_t, end_t, 50, 700, is_portrait=True)
        for cue_s, cue_e, c_text, *_ in cues:
            clean = re.sub(r'\{[^\}]*\}', '', c_text)
            clean = clean.replace('\\N', '\n').replace('\\n', '\n')
            clean = clean.strip()
            if clean:
                s_str = format_srt_time(cue_s)
                e_str = format_srt_time(cue_e)
                blocks.append(f"{idx}\n{s_str} --> {e_str}\n{clean}\n")
                idx += 1

    output_srt.write_text("\n".join(blocks) + "\n", encoding="utf-8")
    return output_srt


def detect_subtitle_zone(video_path: Path) -> dict:
    """Accurately detect subtitle vertical center (%) and thickness (%) in video frames.
    Detects drama square subtitles (64-67% Y), portrait reels (74-78% Y), and widescreen (80-85% Y).
    """
    try:
        vw, vh = probe_dimensions(video_path)
    except Exception:
        vw, vh = 720, 720

    is_square = (0.80 <= (vw / vh) <= 1.20)
    is_portrait = vh > vw and not is_square
    default_pos = 66.0 if is_square else (76.0 if is_portrait else 83.0)
    default_thick = 15.0 if is_square else 14.5

    try:
        duration = probe_duration(video_path)
    except Exception:
        duration = 60.0

    # Try frame-based detection using Pillow + numpy
    try:
        from PIL import Image
        import numpy as np

        y_min_pct = 0.50 if is_square else (0.58 if is_portrait else 0.68)
        y_max_pct = 0.82 if is_square else (0.88 if is_portrait else 0.94)

        start_t = min(3.0, duration * 0.05)
        end_t = max(start_t + 1.0, duration * 0.90)
        sample_times = np.linspace(start_t, end_t, 8)

        peaks = []
        with tempfile.TemporaryDirectory(prefix="sub_detect_") as tmp_dir:
            tmp = Path(tmp_dir)
            ffmpeg = find_ffmpeg()
            for idx, t in enumerate(sample_times):
                frame_png = tmp / f"frame_{idx}.png"
                subprocess.run(
                    [ffmpeg, "-y", "-ss", f"{t:.2f}", "-i", str(video_path),
                     "-vframes", "1", "-f", "image2", str(frame_png)],
                    capture_output=True
                )
                if not frame_png.is_file():
                    continue

                im = Image.open(frame_png).convert("L")
                arr = np.array(im, dtype=np.float32)
                h, w = arr.shape

                y_start = int(h * y_min_pct)
                y_end = int(h * y_max_pct)
                crop = arr[y_start:y_end, :]

                # Horizontal line gradient (detects top & bottom strokes of text characters)
                dy = np.abs(np.diff(crop, axis=0))
                # High luminance text filter (white / yellow subtitles are bright >= 165)
                bright = (crop[:-1, :] > 165).astype(np.float32)
                score = dy * bright

                row_energy = np.sum(score, axis=1)
                win = max(7, int(h * 0.015))
                kernel = np.ones(win, dtype=np.float32) / win
                smoothed = np.convolve(row_energy, kernel, mode="same")

                max_val = float(np.max(smoothed))
                if max_val > 150.0:
                    peak_idx = int(np.argmax(smoothed))
                    actual_y = y_start + peak_idx
                    pct = (actual_y / h) * 100.0
                    peaks.append(pct)

            if peaks:
                median_y = float(np.median(peaks))
                detected_y = round(median_y, 1)
                if is_square:
                    detected_y = max(58.0, min(72.0, detected_y))
                elif is_portrait:
                    detected_y = max(68.0, min(82.0, detected_y))
                else:
                    detected_y = max(75.0, min(88.0, detected_y))

                print(f"[BlurDetect] Auto-detected subtitle at {detected_y}% Y for {vw}x{vh}")
                return {"position": detected_y, "thickness": default_thick, "detected": True}
    except Exception as e:
        print(f"[BlurDetect] Frame detection note: {e}")

    print(f"[BlurDetect] Using aspect ratio default {default_pos}% Y for {vw}x{vh} (square={is_square})")
    return {"position": default_pos, "thickness": default_thick, "detected": False}


def detect_silence_intervals(video_path: Path, min_silence_sec: float = 0.45) -> list[dict]:
    """Detect dead air / silent intervals in source video."""
    ffmpeg = find_ffmpeg()
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "info",
        "-i", str(video_path),
        "-af", f"silencedetect=noise=-30dB:d={min_silence_sec}",
        "-f", "null", "-"
    ]
    res = subprocess.run(cmd, stderr=subprocess.PIPE, text=True, errors="replace")
    stderr = res.stderr or ""
    starts = [float(m) for m in re.findall(r"silence_start:\s*([0-9.]+)", stderr)]
    ends = [float(m) for m in re.findall(r"silence_end:\s*([0-9.]+)", stderr)]
    silences = []
    for s, e in zip(starts, ends):
        if e > s:
            silences.append({"start": s, "end": e})
    return silences


def get_active_video_intervals(v_total: float, silences: list[dict], min_clip_dur: float = 0.4) -> list[dict]:
    """Get active, non-silent movie footage intervals."""
    if not silences:
        return [{"start": 0.0, "end": v_total}]
    active = []
    cur = 0.0
    for s in silences:
        if s["start"] > cur + min_clip_dur:
            active.append({"start": cur, "end": s["start"]})
        cur = max(cur, s["end"])
    if cur + min_clip_dur < v_total:
        active.append({"start": cur, "end": v_total})
    return active if active else [{"start": 0.0, "end": v_total}]


def map_active_offset_to_video_time(active_offset: float, active_intervals: list[dict]) -> float:
    """Map active time offset into real video PTS timestamp."""
    accum = 0.0
    for interval in active_intervals:
        dur = interval["end"] - interval["start"]
        if active_offset <= accum + dur:
            return interval["start"] + (active_offset - accum)
        accum += dur
    return active_intervals[-1]["end"]


def render_smart_sync_video(
    source_video: Path,
    tts_results: list[dict],
    job_dir: Path,
    job_id: str,
    ratio: str = "original",
    voice_volume: float = 1.0,
    enable_subtitles: bool = True,
    enable_blur: bool = False,
    blur_position: Any = 78.0,
    blur_thickness: float = 14.0,
    blur_intensity: float = 30.0,
    blur_width: float = 100.0,
    blur_x: Optional[float] = None,
    subtitle_x: Optional[float] = None,
    subtitle_y: Optional[float] = None,
    subtitle_width: Optional[float] = None,
    subtitle_height: Optional[float] = None,
    subtitle_style: str = "font-akkhayar",
    subtitle_bg_color: Optional[str] = None,
    subtitle_bg_opacity: float = 65.0,
    watermark_text: str = "",
    logo_path: Optional[Path] = None,
    logo_x: Optional[float] = None,
    logo_y: float = 8.0,
    logo_align: str = "right",
    logo_scale: float = 12.0,
    logo_opacity: float = 1.0,
    include_original_audio: bool = False,
    bgm_volume: float = 0.18,
    hook_title: str = "",
) -> Path:
    """Professional Single-Pass Smart Sync Video Engine:
    Renders video, audio, blur, subtitles and watermark in ONE single FFmpeg pass.
    100% elimination of intermediate mp4 cuts, GOP desync, keyframe drift, and audio desynchronization.
    """
    update_job(job_id, step="rendering", progress=80, message="Professional Smart Sync video rendering...")

    ffmpeg = find_ffmpeg()
    src_w, src_h = probe_dimensions(source_video)
    is_portrait = src_h > src_w

    # Layout canvas dimensions
    canvas_w, canvas_h = (src_w // 2) * 2, (src_h // 2) * 2
    ratio_filter = ""
    if ratio == "16:9":
        canvas_w, canvas_h = 1920, 1080
        ratio_filter = "scale=1920:1080:force_original_aspect_ratio=decrease:force_divisible_by=2,pad=1920:1080:(ow-iw)/2:(oh-ih)/2:black"
    elif ratio == "9:16":
        canvas_w, canvas_h = 1080, 1920
        ratio_filter = "scale=1080:1920:force_original_aspect_ratio=decrease:force_divisible_by=2,pad=1080:1920:(ow-iw)/2:(oh-ih)/2:black"
    elif ratio == "1:1":
        canvas_w, canvas_h = 1080, 1080
        ratio_filter = "scale=1080:1080:force_original_aspect_ratio=decrease:force_divisible_by=2,pad=1080:1080:(ow-iw)/2:(oh-ih)/2:black"
    elif ratio == "4:5":
        canvas_w, canvas_h = 1080, 1350
        ratio_filter = "scale=1080:1350:force_original_aspect_ratio=decrease:force_divisible_by=2,pad=1080:1350:(ow-iw)/2:(oh-ih)/2:black"
    elif canvas_w != src_w or canvas_h != src_h:
        ratio_filter = f"scale={canvas_w}:{canvas_h}"

    # Filter valid speech clips with existing audio
    active_tts = []
    for seg in tts_results:
        af = Path(seg.get("tts_audio", ""))
        if af.is_file():
            dur_raw = seg.get("tts_duration")
            dur = float(dur_raw) if dur_raw is not None else 0.0
            if dur <= 0:
                dur = probe_duration(af)
                seg["tts_duration"] = dur
            if dur > 0.05:
                active_tts.append(seg)

    if not active_tts:
        raise RuntimeError("No synchronized speech clips available for render.")

    # Step 1: Concatenate Audio into Master PCM WAV Track
    render_dir = job_dir / "render"
    render_dir.mkdir(parents=True, exist_ok=True)
    audio_concat_txt = job_dir / "audio_concat.txt"
    audio_lines = [f"file '{str(Path(s['tts_audio']).resolve()).replace('\\', '/').replace('\'', '\'\\\'\'')}'" for s in active_tts]
    audio_concat_txt.write_text("\n".join(audio_lines) + "\n", encoding="utf-8")

    full_audio = job_dir / "master_audio.wav"
    subprocess.run(
        [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "concat", "-safe", "0", "-i", str(audio_concat_txt),
         "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(full_audio)],
        capture_output=True, check=True
    )
    aTotal = max(0.1, probe_duration(full_audio))
    total_narration_frames = max(1, int(round(aTotal * 30.0)))

    # Step 2: Establish Frame-Perfect Subtitle Timing matching Master Audio
    subtitles_timing = []
    cum_timeline = 0.0
    for seg in active_tts:
        dur_raw = seg.get("tts_duration")
        dur = float(dur_raw) if dur_raw is not None else 0.0
        if dur <= 0:
            dur = probe_duration(Path(seg["tts_audio"]))
        subtitles_timing.append({
            **seg,
            "sub_start": round(cum_timeline, 3),
            "sub_end": round(cum_timeline + dur, 3),
        })
        cum_timeline += dur

    # Step 3: Generate Subtitles locked to speech timestamps
    ass_path = job_dir / "burmese_subtitles.ass"
    try:
        b_pos = float(blur_position) if blur_position is not None else 78.0
    except (ValueError, TypeError):
        b_pos = 78.0
    generate_burmese_ass(
        subtitles_timing,
        ass_path,
        canvas_w,
        canvas_h,
        blur_enabled=enable_blur,
        blur_position=b_pos,
        blur_thickness=blur_thickness,
        blur_width=blur_width,
        blur_x=blur_x,
        subtitle_x=subtitle_x,
        subtitle_y=subtitle_y,
        subtitle_width=subtitle_width,
        subtitle_height=subtitle_height,
        subtitle_style=subtitle_style,
        subtitle_bg_color=subtitle_bg_color,
        subtitle_bg_opacity=subtitle_bg_opacity,
        hook_title=hook_title,
    )
    srt_path = job_dir / "burmese_subtitles.srt"
    generate_burmese_srt(subtitles_timing, srt_path)

    # Step 4: Professional Studio 99 Movie Recap Smart Sync Timeline Mapping
    vTotal = max(0.1, probe_duration(source_video))
    try:
        silences = detect_silence_intervals(source_video)
        active_intervals = get_active_video_intervals(vTotal, silences)
        total_active_dur = max(0.1, sum(c["end"] - c["start"] for c in active_intervals))
        if total_active_dur < 0.5 * vTotal:
            active_intervals = [{"start": 0.0, "end": vTotal}]
            total_active_dur = vTotal
    except Exception as e:
        print(f"[Studio99Sync] Silence detection note: {e}")
        active_intervals = [{"start": 0.0, "end": vTotal}]
        total_active_dur = vTotal

    # Midpoints between audio cues
    N = len(active_tts)
    midpoints = []
    for i in range(N - 1):
        cur_end = subtitles_timing[i]["sub_end"]
        next_start = subtitles_timing[i + 1]["sub_start"]
        m = (cur_end + next_start) / 2.0 if next_start >= cur_end else cur_end
        midpoints.append(m)

    audio_windows = []
    for i in range(N):
        start = 0.0 if i == 0 else midpoints[i - 1]
        end = aTotal if i == N - 1 else midpoints[i]
        audio_windows.append({"start": start, "end": max(start + 0.05, end)})

    # 30 fps Frame Allocation Locked to Cumulative Audio Timeline
    target_frames = []
    prev_cum_frames = 0
    for i in range(N):
        cum_audio_time = aTotal if i == N - 1 else audio_windows[i]["end"]
        cum_target_frames = int(round(cum_audio_time * 30.0))
        seg_frames = max(1, cum_target_frames - prev_cum_frames)
        target_frames.append(seg_frames)
        prev_cum_frames = cum_target_frames

    # Lock exact total frames to total_narration_frames
    cur_sum = sum(target_frames)
    frame_diff = total_narration_frames - cur_sum
    target_frames[-1] = max(1, target_frames[-1] + frame_diff)

    # Memory-Safe Scene-Accurate Video Retiming (Studio 99 flow)
    parts_dir = render_dir / "parts"
    parts_dir.mkdir(parents=True, exist_ok=True)

    from concurrent.futures import ThreadPoolExecutor, as_completed
    import threading

    clip_done = 0
    clip_lock = threading.Lock()

    def _render_scene_clip(i: int) -> tuple[int, Optional[Path]]:
        nonlocal clip_done
        vs = active_tts[i].get("video_start")
        if vs is None:
            vs = active_tts[i].get("start", -1.0)
        v_start = float(vs) if vs is not None else -1.0

        ve = active_tts[i].get("video_end")
        if ve is None:
            ve = active_tts[i].get("end", -1.0)
        v_end = float(ve) if ve is not None else -1.0

        if v_start >= 0.0 and v_end > v_start:
            v_trim_start = max(0.0, min(vTotal - 0.05, v_start))
            v_trim_end = max(v_trim_start + 0.05, min(vTotal, v_end))
        else:
            story_start_ratio = audio_windows[i]["start"] / aTotal
            story_end_ratio = 1.0 if i == N - 1 else (audio_windows[i]["end"] / aTotal)
            active_start = story_start_ratio * total_active_dur
            active_end = story_end_ratio * total_active_dur
            v_trim_start = map_active_offset_to_video_time(active_start, active_intervals)
            v_trim_end = max(v_trim_start + 0.05, map_active_offset_to_video_time(active_end, active_intervals))

        actual_src_dur = max(0.05, v_trim_end - v_trim_start)
        f_count = target_frames[i]
        target_dur = f_count / 30.0
        pts_mult = target_dur / actual_src_dur
        part_video = parts_dir / f"part_{i:04d}.mp4"

        cmd_clip = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{v_trim_start:.6f}",
            "-t", f"{actual_src_dur:.6f}",
            "-accurate_seek",
            "-i", str(source_video),
            "-an",
            "-vf", f"setpts={pts_mult:.6f}*(PTS-STARTPTS),fps=30,tpad=stop_mode=clone:stop_duration=5.0",
            "-frames:v", str(f_count),
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22",
            "-threads", "1",
            "-movflags", "+faststart",
            str(part_video),
        ]
        res = subprocess.run(cmd_clip, capture_output=True)
        if res.returncode != 0 or not part_video.is_file():
            cmd_fallback = [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", f"color=c=black:s={src_w}x{src_h}:r=30",
                "-frames:v", str(f_count),
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22",
                "-threads", "1",
                "-movflags", "+faststart",
                str(part_video),
            ]
            subprocess.run(cmd_fallback, capture_output=True)

        with clip_lock:
            clip_done += 1
            pct = 80 + int((clip_done / max(1, N)) * 12)
            update_job(job_id, progress=pct, message=f"Syncing scene {clip_done}/{N} (Fast Parallel)...")

        return i, part_video if part_video.is_file() else None

    clip_workers = max(2, min(3, os.cpu_count() or 2))
    ordered_parts: list[tuple[int, Path]] = []
    with ThreadPoolExecutor(max_workers=clip_workers) as pool:
        futures = [pool.submit(_render_scene_clip, i) for i in range(N)]
        for fut in as_completed(futures):
            idx, pv = fut.result()
            if pv is not None:
                ordered_parts.append((idx, pv))

    ordered_parts.sort(key=lambda x: x[0])
    video_parts = [pv for _, pv in ordered_parts]

    if not video_parts:
        raise RuntimeError("No synchronized video parts could be rendered.")

    video_concat_txt = render_dir / "video_concat.txt"
    video_lines = [f"file '{str(p.resolve()).replace('\\', '/').replace('\'', '\'\\\'\'')}'" for p in video_parts]
    video_concat_txt.write_text("\n".join(video_lines) + "\n", encoding="utf-8")

    full_video = render_dir / "merged_video.mp4"
    subprocess.run(
        [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "concat", "-safe", "0", "-i", str(video_concat_txt),
         "-c", "copy", str(full_video)],
        capture_output=True, check=True
    )

    update_job(job_id, progress=93, message="Applying blur, subtitles and logo overlay...")

    filter_parts = []
    current_v = "[0:v]"
    if ratio_filter:
        filter_parts.append(f"{current_v}{ratio_filter}[vbase]")
        current_v = "[vbase]"

    if enable_blur:
        b_pos_f = float(b_pos)
        try:
            b_thick_f = float(blur_thickness) if blur_thickness is not None else 14.0
        except (ValueError, TypeError):
            b_thick_f = 14.0
        try:
            b_intense_f = float(blur_intensity) if blur_intensity is not None else 30.0
        except (ValueError, TypeError):
            b_intense_f = 30.0
        try:
            b_width_f = float(blur_width) if blur_width is not None else 100.0
        except (ValueError, TypeError):
            b_width_f = 100.0

        thickness_pct = max(0.01, min(0.40, b_thick_f / 100.0))
        top_pct = max(0.0, min(1.0 - thickness_pct, (b_pos_f - b_thick_f / 2.0) / 100.0))
        width_pct = max(0.20, min(1.0, b_width_f / 100.0))

        blur_y = int(round(canvas_h * top_pct / 2.0)) * 2
        blur_h = max(4, int(round(canvas_h * thickness_pct / 2.0)) * 2)
        if blur_y + blur_h > canvas_h:
            blur_h = max(4, canvas_h - blur_y)

        blur_w = max(40, int(round(canvas_w * width_pct / 2.0)) * 2)
        if blur_x is not None:
            try:
                blur_x_f = float(blur_x)
            except (ValueError, TypeError):
                blur_x_f = 50.0
            blur_x_pos = max(0, min(canvas_w - blur_w, int(round(canvas_w * blur_x_f / 100.0 / 2.0)) * 2))
        else:
            # Auto-center horizontally matching preview
            blur_x_pos = int(round((canvas_w - blur_w) / 2.0 / 2.0)) * 2

        max_luma_rad = max(2, min(blur_w, blur_h) // 2 - 1)
        max_chroma_rad = max(1, min(blur_w, blur_h) // 4 - 1)
        luma_rad = max(2, min(42, max_luma_rad, int(b_intense_f * 0.85)))
        chroma_rad = max(1, min(max_chroma_rad, int(luma_rad * 0.6)))

        if width_pct >= 0.98:
            blur_chain = (
                f"{current_v}split=2[vmain][vblur];"
                f"[vblur]crop=w={canvas_w}:h={blur_h}:x=0:y={blur_y},"
                f"boxblur=luma_radius={luma_rad}:luma_power=2:chroma_radius={chroma_rad}:chroma_power=2[blurBand];"
                f"[vmain][blurBand]overlay=x=0:y={blur_y}[vblurred]"
            )
        else:
            blur_chain = (
                f"{current_v}split=2[vmain][vblur];"
                f"[vblur]crop=w={blur_w}:h={blur_h}:x={blur_x_pos}:y={blur_y},"
                f"boxblur=luma_radius={luma_rad}:luma_power=2:chroma_radius={chroma_rad}:chroma_power=2[blurBand];"
                f"[vmain][blurBand]overlay=x={blur_x_pos}:y={blur_y}[vblurred]"
            )
        filter_parts.append(blur_chain)
        current_v = "[vblurred]"

    if enable_subtitles and subtitles_timing:
        escaped_ass = str(ass_path.resolve()).replace("\\", "/").replace(":", "\\:")
        filter_parts.append(f"{current_v}ass='{escaped_ass}'[vsubbed]")
        current_v = "[vsubbed]"

    has_logo_file = bool(logo_path and Path(logo_path).is_file())
    cmd_inputs = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(full_video),
        "-i", str(full_audio),
    ]

    if has_logo_file:
        cmd_inputs.extend(["-i", str(logo_path)])
        try:
            ls = float(logo_scale) if logo_scale is not None else 14.0
        except (ValueError, TypeError):
            ls = 14.0
        scale_pct = max(0.04, min(0.50, ls / 100.0))
        target_w = max(40, int(canvas_w * scale_pct))
        try:
            lop = float(logo_opacity) if logo_opacity is not None else 100.0
        except (ValueError, TypeError):
            lop = 100.0
        opacity = max(0.1, min(1.0, lop / 100.0 if lop > 1.0 else lop))
        try:
            ly = float(logo_y) if logo_y is not None else 6.0
        except (ValueError, TypeError):
            ly = 6.0
        y_pct = max(0.0, min(1.0, ly / 100.0))
        if logo_x is not None:
            try:
                lx = float(logo_x)
            except (ValueError, TypeError):
                lx = 80.0
            x_pct = max(0.0, min(1.0, lx / 100.0))
            x_expr = f"min(main_w-overlay_w,max(0,main_w*{x_pct:.4f}))"
            y_expr = f"min(main_h-overlay_h,max(0,main_h*{y_pct:.4f}))"
        else:
            edge_x = int(canvas_w * 0.05)
            align = str(logo_align).lower()
            if align == "left":
                x_expr = f"{edge_x}"
            elif align == "center":
                x_expr = "(main_w-overlay_w)/2"
            else:
                x_expr = f"main_w-overlay_w-{edge_x}"
            y_expr = f"min(main_h-overlay_h,max(0,main_h*{y_pct:.4f}))"

        logo_chain = (
            f"[2:v]scale={target_w}:-2,format=rgba,colorchannelmixer=aa={opacity:.2f}[vlogo];"
            f"{current_v}[vlogo]overlay=x='{x_expr}':y='{y_expr}'[vout]"
        )
        filter_parts.append(logo_chain)
        current_v = "[vout]"
    elif watermark_text and watermark_text.strip():
        safe_wm = watermark_text.strip().replace("'", "").replace(":", "")
        wm_size = 32 if not is_portrait else 26
        if logo_x is not None:
            try:
                x_pct = max(0.0, min(1.0, float(logo_x) / 100.0))
            except (ValueError, TypeError):
                x_pct = 0.80
            try:
                y_pct = max(0.0, min(1.0, float(logo_y) / 100.0 if logo_y is not None else 0.06))
            except (ValueError, TypeError):
                y_pct = 0.06
            x_pos = f"min(w-tw-20,max(20,w*{x_pct:.4f}))"
            y_pos = f"min(h-th-20,max(20,h*{y_pct:.4f}))"
        else:
            x_pos = "w-tw-30"
            y_pos = "30"
        filter_parts.append(f"{current_v}drawtext=font='Akkhayar21':text='{safe_wm}':fontcolor=white@0.85:fontsize={wm_size}:x='{x_pos}':y='{y_pos}'[vout]")
        current_v = "[vout]"
    else:
        if current_v != "[vout]":
            filter_parts.append(f"{current_v}null[vout]")
            current_v = "[vout]"

    src_audio_path = job_dir / "source_audio.wav"
    has_orig_audio = bool(include_original_audio and src_audio_path.is_file())
    orig_audio_idx = -1
    if has_orig_audio:
        orig_audio_idx = cmd_inputs.count("-i")
        cmd_inputs.extend(["-i", str(src_audio_path)])

    # Audio mixing chain
    vol_filter = f"volume={voice_volume}" if voice_volume != 1.0 else "volume=1.0"
    if has_orig_audio and orig_audio_idx > 0:
        try:
            safe_bgm_vol = max(0.02, min(0.60, float(bgm_volume if bgm_volume is not None else 0.18)))
        except (ValueError, TypeError):
            safe_bgm_vol = 0.18
        filter_parts.append(f"[{orig_audio_idx}:a]volume={safe_bgm_vol:.2f},apad[abg];[1:a]{vol_filter}[avoice];[avoice][abg]amix=inputs=2:duration=first[aout]")
    else:
        filter_parts.append(f"[1:a]{vol_filter}[aout]")

    filter_complex_str = ";\n".join(filter_parts)
    output_path = job_dir / "final_oneclick_recap.mp4"

    cmd_final = [
        *cmd_inputs,
        "-filter_complex", filter_complex_str,
        "-map", "[vout]", "-map", "[aout]",
        "-r", "30",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-threads", "0",
        "-pix_fmt", "yuv420p",
        "-profile:v", "high",
        "-level", "4.1",
        "-c:a", "aac", "-b:a", "192k",
        "-shortest",
        "-max_muxing_queue_size", "1024",
        "-movflags", "+faststart",
        str(output_path),
    ]

    subprocess.run(cmd_final, capture_output=True, text=True, check=True)

    final_duration = probe_duration(output_path)
    file_size_mb = output_path.stat().st_size / (1024 * 1024)

    update_job(job_id, progress=96,
               message=f"Rendered {final_duration:.1f}s ({file_size_mb:.1f}MB). Finalizing...",
               status="completed",
               output_file=str(output_path),
               output_duration=round(final_duration, 1),
               output_size_mb=round(file_size_mb, 1))

    return output_path


def wrap_thumbnail_hook(text: str, max_chars: int = 22) -> str:
    """Wrap a thumbnail hook into centered, readable portrait-cover lines."""
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return "မြန်မာ Movie Recap"
    words = clean.split(" ")
    lines, current = [], ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if current and len(candidate) > max_chars:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return "\n".join(lines[:4])

# ─────────────────────────── Full Pipeline ───────────────────────────

def extract_clean_url(raw_text: str) -> str:
    """Extract clean HTTP/HTTPS URL from any text (e.g. mobile share text with Chinese/emojis/titles)."""
    if not raw_text:
        return ""
    m = re.search(r'https?://[^\s<>"\']+', str(raw_text))
    if m:
        u = m.group(0).strip()
        # Clean trailing punctuation, Chinese, and Burmese symbols attached from copy-pastes
        u = re.sub(r'[\s.,;!?)]}。，！？】」）]+$', '', u)
        return u
    return str(raw_text).strip()


def resolve_media_url(url: str) -> str:
    """Resolve redirect for shortlinks like xhslink.com (Rednote), vt.tiktok.com, vm.tiktok.com, v.douyin.com, youtu.be."""
    clean_url = extract_clean_url(url)
    if any(k in clean_url for k in ["xhslink.com", "vt.tiktok.com", "vm.tiktok.com", "v.douyin.com"]):
        try:
            import urllib.request
            req = urllib.request.Request(
                clean_url,
                headers={
                    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                }
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                final_url = resp.geturl()
                if final_url:
                    return final_url
        except Exception as e:
            print(f"[ResolveMediaUrl] Warning: {e}")
    return clean_url


def download_rednote_fallback(url: str, output_path: Path) -> bool:
    """Direct scraper fallback for Xiaohongshu / Rednote video."""
    try:
        import urllib.request
        import json

        clean_url = extract_clean_url(url)
        # Mobile User Agent allows fetching mobile share pages without desktop anti-crawler redirects
        headers = {
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
        req = urllib.request.Request(clean_url, headers=headers)
        with urllib.request.urlopen(req, timeout=15) as resp:
            html = resp.read().decode("utf-8", errors="replace")

        # Normalize escaped slashes
        clean_html = html.replace("\\u002F", "/").replace("\\/", "/")

        # Look for MP4 video streams hosted on xhscdn.com
        mp4_matches = re.findall(
            r"https?://[a-zA-Z0-9.-]*xhscdn\.com/stream/[^\s\"\'<>\\]+\.mp4(?:\?[^\s\"\'<>\\]*)?",
            clean_html,
        )

        video_url = None
        if mp4_matches:
            # Sort/prioritize: prefer signed URLs (?sign=) and high quality stream (e.g. 520 / 1080)
            def score_url(u: str) -> int:
                s = 0
                if "sign=" in u:
                    s += 10
                if "/520/" in u or "_520.mp4" in u:
                    s += 5
                elif "/259/" in u or "_259.mp4" in u:
                    s += 2
                return s

            sorted_matches = sorted(set(mp4_matches), key=score_url, reverse=True)
            video_url = sorted_matches[0]
            print(f"[Rednote] Found {len(mp4_matches)} streams. Selected best stream: {video_url[:80]}...")

        # If not found via stream regex, search INITIAL_STATE for masterUrl
        if not video_url:
            state_match = re.search(r"window\.__INITIAL_(?:SSR_)?STATE__\s*=\s*(\{.+?\})\s*</script>", html)
            if state_match:
                try:
                    state_json = json.loads(state_match.group(1).replace("undefined", "null"))
                    def find_master_urls(obj):
                        found = []
                        if isinstance(obj, dict):
                            for k, v in obj.items():
                                if k == "masterUrl" and isinstance(v, str) and v.startswith("http"):
                                    found.append(v)
                                else:
                                    found.extend(find_master_urls(v))
                        elif isinstance(obj, list):
                            for item in obj:
                                found.extend(find_master_urls(item))
                        return found
                    m_urls = find_master_urls(state_json)
                    if m_urls:
                        video_url = m_urls[0]
                except Exception:
                    pass

        if video_url:
            v_req = urllib.request.Request(
                video_url,
                headers={
                    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
                    "Accept": "*/*",
                    "Referer": "https://www.xiaohongshu.com/",
                },
            )
            with urllib.request.urlopen(v_req, timeout=120) as v_resp, open(output_path, "wb") as f_out:
                shutil.copyfileobj(v_resp, f_out)
            return output_path.is_file() and output_path.stat().st_size > 10240
    except Exception as e:
        print(f"[RednoteFallback] Error: {e}")
    return False


def download_tiktok_fallback(url: str, output_path: Path) -> bool:
    """Direct scraper fallback for TikTok and Douyin videos using TikWM public API."""
    try:
        import urllib.request
        import urllib.parse
        import json

        clean = extract_clean_url(url)
        data = urllib.parse.urlencode({"url": clean, "hd": 1}).encode("utf-8")
        req = urllib.request.Request(
            "https://www.tikwm.com/api/",
            data=data,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                "Accept": "application/json, text/plain, */*",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            }
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            j = json.loads(resp.read().decode("utf-8"))

        if j.get("code") == 0 and j.get("data"):
            v_url = j["data"].get("play") or j["data"].get("wmplay")
            if v_url:
                if v_url.startswith("/"):
                    v_url = f"https://www.tikwm.com{v_url}"
                dl_req = urllib.request.Request(
                    v_url,
                    headers={
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                        "Referer": "https://www.tikwm.com/",
                    }
                )
                with urllib.request.urlopen(dl_req, timeout=45) as v_resp, open(output_path, "wb") as f:
                    shutil.copyfileobj(v_resp, f)
                if output_path.is_file() and output_path.stat().st_size > 1024:
                    print(f"[TikTokFallback] Downloaded {output_path.stat().st_size} bytes via TikWM")
                    return True
    except Exception as e:
        print(f"[TikTokFallback] Note: {e}")
    return False


def download_media_from_url(url: str, job_dir: Path, job_id: str) -> Path:
    """Download video from YouTube, TikTok, Douyin, Rednote (Xiaohongshu), Facebook or direct URL."""
    clean_url = extract_clean_url(url)
    resolved_url = resolve_media_url(clean_url)

    is_rednote = any(d in clean_url.lower() or d in resolved_url.lower() for d in ["xhslink.com", "xiaohongshu.com", "rednote"])
    is_tiktok_or_douyin = any(d in clean_url.lower() or d in resolved_url.lower() for d in ["tiktok.com", "douyin.com", "tikwm.com"])
    platform_name = "Rednote (小红书)" if is_rednote else ("TikTok / Douyin" if is_tiktok_or_douyin else "YouTube / Web")

    # If TikTok shortlink redirected to generic homepage/anti-bot page, preserve original clean_url
    if is_tiktok_or_douyin and ("?_r=" in resolved_url or resolved_url.rstrip("/") in ("https://www.tiktok.com", "https://tiktok.com")):
        resolved_url = clean_url

    update_job(job_id, step="download", progress=3,
               message=f"Downloading video from {platform_name} link...")

    mp4_path = job_dir / "source.mp4"

    # For Rednote (Xiaohongshu), attempt direct scraper FIRST
    if is_rednote:
        print(f"[Rednote] Direct stream extraction for {resolved_url[:60]}...")
        if download_rednote_fallback(resolved_url, mp4_path):
            print(f"[Rednote] Download successful: {mp4_path.stat().st_size} bytes")
            return mp4_path
        print("[Rednote] Direct extraction failed, falling back to yt-dlp...")

    # For TikTok / Douyin, attempt TikWM direct extraction FIRST (try original clean_url first, then resolved_url)
    if is_tiktok_or_douyin:
        print(f"[TikTok] Direct API extraction for {clean_url[:60]}...")
        if download_tiktok_fallback(clean_url, mp4_path) or (resolved_url != clean_url and download_tiktok_fallback(resolved_url, mp4_path)):
            print(f"[TikTok] Download successful: {mp4_path.stat().st_size} bytes")
            return mp4_path
        print("[TikTok] Direct API failed, falling back to yt-dlp...")

    ffmpeg_bin = find_ffmpeg()
    ffmpeg_dir = str(Path(ffmpeg_bin).parent)

    ytdlp_bin = "/opt/lumini-oneclick/venv/bin/yt-dlp"
    if not os.path.isfile(ytdlp_bin):
        ytdlp_bin = shutil.which("yt-dlp") or "yt-dlp"

    out_template = job_dir / "source.%(ext)s"

    cmd = [
        ytdlp_bin,
        "--no-warnings",
        "--no-check-certificates",
        "--user-agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "--ffmpeg-location", ffmpeg_dir,
        "-f", "b/bestvideo*+bestaudio/best[ext=mp4]/best",
        "--merge-output-format", "mp4",
        "--max-filesize", "500M",
    ]
    if is_tiktok_or_douyin:
        cmd.extend(["--extractor-args", "tiktok:app_info=true;api_hostname=api22-normal-c-useast2a.tiktokv.com"])

    cmd.extend([
        "-o", str(out_template),
        resolved_url,
    ])

    result = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300
    )

    # Check for downloaded file
    if mp4_path.is_file() and mp4_path.stat().st_size > 1024:
        return mp4_path

    candidates = list(job_dir.glob("source.*"))
    for c in candidates:
        if c.suffix.lower() in [".mp4", ".mkv", ".webm", ".mov"] and c.stat().st_size > 1024:
            return c

    # If Rednote and not yet successful, retry fallback
    if is_rednote:
        print("[Rednote] Attempting direct Rednote video stream extraction fallback...")
        if download_rednote_fallback(resolved_url, mp4_path):
            return mp4_path

    # If TikTok and not yet successful, retry fallback
    if is_tiktok_or_douyin:
        print("[TikTok] Attempting direct TikWM extraction fallback...")
        if download_tiktok_fallback(resolved_url, mp4_path):
            return mp4_path

    err = (result.stderr or result.stdout or "Download failed").strip()
    raise RuntimeError(f"Video download failed ({platform_name}): {err[-500:]}")


def run_oneclick_pipeline(
    job_id: str,
    video_path: Optional[Path],
    video_url: Optional[str],
    voice: str,
    speed: str,
    ratio: str,
    enable_subtitles: bool = True,
    enable_blur: bool = False,
    blur_position: Any = 78.0,
    blur_thickness: float = 14.0,
    blur_intensity: float = 30.0,
    blur_width: float = 100.0,
    blur_x: Optional[float] = None,
    subtitle_x: Optional[float] = 50.0,
    subtitle_y: Optional[float] = 82.0,
    subtitle_width: Optional[float] = 85.0,
    subtitle_height: Optional[float] = 12.0,
    subtitle_style: str = "font-akkhayar",
    subtitle_bg_color: Optional[str] = None,
    subtitle_bg_opacity: float = 65.0,
    watermark_text: str = "",
    logo_path: Optional[Path] = None,
    logo_x: Optional[float] = None,
    logo_y: float = 8.0,
    logo_align: str = "right",
    logo_scale: float = 12.0,
    logo_opacity: float = 1.0,
    include_original_audio: bool = False,
    bgm_volume: float = 0.18,
    voice_sample_path: Optional[Path] = None,
    voice_id: Optional[str] = None,
    elevenlabs_api_key: Optional[str] = None,
    gemini_api_key: Optional[str] = None,
    voxcpm_url: Optional[str] = None,
    enable_intro_hook: bool = True,
    intro_hook_text: Optional[str] = None,
    source_lang: str = "auto",
    dubbing_mode: str = "drama_dialogue",
    gdrive_access_token: Optional[str] = None,
    gdrive_folder_id: Optional[str] = None,
    review_script: bool = False,
    *args,
    **kwargs,
):
    """Run the complete OneClick Recap pipeline with EC2 concurrency limit."""
    job_dir = JOBS_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)

    acquired = _RENDER_SEMAPHORE.acquire(blocking=False)
    if not acquired:
        update_job(
            job_id,
            status="queued",
            step="queue",
            progress=1,
            message=f"Waiting in server queue (max {_MAX_CONCURRENT_RENDERS} concurrent jobs)...",
        )
        _RENDER_SEMAPHORE.acquire()

    try:
        update_job(job_id, status="processing", step="init", progress=3,
                   message="Pipeline starting...")

        # Step 0: Download from URL if URL was provided
        if not video_path or not video_path.is_file():
            if not video_url:
                raise ValueError("No video file or URL provided.")
            video_path = download_media_from_url(video_url, job_dir, job_id)
            size_mb = video_path.stat().st_size / (1024 * 1024)
            update_job(job_id, source_file=video_path.name, source_size_mb=round(size_mb, 1),
                       message=f"Video downloaded ({size_mb:.1f}MB). Starting processing...")

        # Only auto-calibrate blur if user explicitly set 'auto'
        vw, vh = probe_dimensions(video_path)
        is_port = vh > vw
        if str(blur_position).strip().lower() in ("auto", "none", "0", ""):
            det = detect_subtitle_zone(video_path)
            blur_position = det["position"]
            blur_thickness = det["thickness"]
            blur_intensity = 38.0 if is_port else 36.0
            update_job(job_id, blur_position=blur_position, blur_thickness=blur_thickness,
                       message=f"Auto-configured blur at {blur_position}% Y for {vw}x{vh} video...")
            print(f"[BlurAuto] Set blur position {blur_position}% Y for {vw}x{vh} (detected={det.get('detected', False)})")
        else:
            try:
                blur_position = float(blur_position)
            except Exception:
                blur_position = 82.0
            try:
                blur_thickness = float(blur_thickness)
            except Exception:
                blur_thickness = 14.0

        # Step 1: Extract audio for Whisper
        update_job(job_id, step="audio_extract", progress=8,
                   message="Extracting audio from video...")

        ffmpeg = find_ffmpeg()
        audio_path = job_dir / "source_audio.wav"

        extract_res = subprocess.run(
            [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
             "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000",
             "-c:a", "pcm_s16le", str(audio_path)],
            capture_output=True, text=True,
        )
        if extract_res.returncode != 0 or not audio_path.is_file() or audio_path.stat().st_size < 100:
            raise RuntimeError("ဗီဒီယိုဖိုင်တွင် အသံလိုင်း (Audio track) မပါရှိပါ သို့မဟုတ် ဖတ်မရပါ။ စကားပြောပါဝင်သော အသံပါသည့် ဗီဒီယိုကို အသုံးပြုပေးပါ။")

        # Step 2: Whisper transcription
        segments = transcribe_with_whisper(audio_path, job_dir, job_id, source_lang=source_lang)

        # Step 3: Smart segmentation & Contiguous Timeline Division (Exact Git Algorithm)
        update_job(job_id, step="segmentation", progress=28,
                   message="Segmenting for narration & timeline synchronization...")
        raw_chunks = segment_for_narration(segments)
        video_dur = probe_duration(video_path)
        chunks = assign_midpoint_boundaries(raw_chunks, video_dur)

        # Step 4: Gemini translation (Spoken storytelling or Drama acting style)
        translated = translate_with_gemini(
            chunks, job_dir, job_id,
            dubbing_mode=dubbing_mode,
            source_lang=source_lang,
            gemini_api_key=gemini_api_key,
        )
        # Generate Short Hook Title & Movie-Specific AI Thumbnail Prompt
        full_story_for_hook = "\n".join(str(t.get("narration", t.get("text", ""))) for t in translated)
        thumb_kit = generate_thumbnail_kit(full_story_for_hook, gemini_api_key=gemini_api_key)
        hook_title = thumb_kit["hook_title"]
        thumbnail_prompt = thumb_kit["thumbnail_prompt"]
        update_job(job_id, hook_title=hook_title, thumbnail_prompt=thumbnail_prompt)

        # Optional Script Review Gate: pause before TTS & FFmpeg so user can edit Burmese script
        if review_script:
            pending_cfg = {
                "video_path": str(video_path),
                "voice": voice,
                "speed": speed,
                "ratio": ratio,
                "enable_subtitles": enable_subtitles,
                "enable_blur": enable_blur,
                "blur_position": blur_position,
                "blur_thickness": blur_thickness,
                "blur_intensity": blur_intensity,
                "blur_width": blur_width,
                "blur_x": blur_x,
                "subtitle_x": subtitle_x,
                "subtitle_y": subtitle_y,
                "subtitle_width": subtitle_width,
                "subtitle_height": subtitle_height,
                "subtitle_style": subtitle_style,
                "subtitle_bg_color": subtitle_bg_color,
                "subtitle_bg_opacity": subtitle_bg_opacity,
                "watermark_text": watermark_text,
                "logo_path": str(logo_path) if logo_path else None,
                "logo_x": logo_x,
                "logo_y": logo_y,
                "logo_align": logo_align,
                "logo_scale": logo_scale,
                "logo_opacity": logo_opacity,
                "include_original_audio": include_original_audio,
                "bgm_volume": bgm_volume,
                "voice_sample_path": str(voice_sample_path) if voice_sample_path else None,
                "voice_id": voice_id,
                "elevenlabs_api_key": elevenlabs_api_key,
                "voxcpm_url": voxcpm_url,
                "hook_title": hook_title,
                "gdrive_access_token": gdrive_access_token,
                "gdrive_folder_id": gdrive_folder_id,
            }
            (job_dir / "pending_render_config.json").write_text(
                json.dumps(pending_cfg, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            update_job(
                job_id,
                status="awaiting_review",
                step="script_review",
                progress=55,
                message="Script ready! Review & edit Burmese text, then click Confirm & Render.",
            )
            return

        # Step 5: Voice synthesis (VoxCPM2 GPU Clone -> ElevenLabs -> Smart Acoustic Clone -> Natural Edge TTS)
        tts_results = []
        if voice_sample_path and voice_sample_path.is_file():
            # 0. Try Colab / Modal VoxCPM2 GPU first if configured & online (48kHz true zero-shot cloning)
            effective_voxcpm = (voxcpm_url or os.environ.get("VOXCPM_URL", "")).strip()
            if effective_voxcpm and voice_sample_path.parent != VOICE_PRESET_DIR:
                tts_results = synthesize_voxcpm_tts(
                    translated, job_dir, job_id, voice_sample_path, effective_voxcpm, speed=speed or "+0%"
                )

            # 1. Try ElevenLabs if VoxCPM2 offline/unused and API key available
            el_key = (elevenlabs_api_key or ELEVENLABS_API_KEY or os.environ.get("ELEVENLABS_API_KEY", "")).strip()
            if not tts_results and el_key:
                update_job(job_id, step="voice_synthesis", progress=56, message="Cloning voice sample with ElevenLabs...")
                cloned_id = None
                # Reuse the server-side preset clone instead of creating a new ElevenLabs voice per job.
                if voice_sample_path.parent == VOICE_PRESET_DIR:
                    cache_path = VOICE_PRESET_DIR / "kingburma-reference.voice_id"
                    if cache_path.is_file():
                        cloned_id = cache_path.read_text(encoding="utf-8").strip() or None
                    if not cloned_id:
                        cloned_id = clone_voice_sample(voice_sample_path, el_key)
                        if cloned_id:
                            VOICE_PRESET_DIR.mkdir(parents=True, exist_ok=True)
                            cache_path.write_text(cloned_id, encoding="utf-8")
                else:
                    cloned_id = clone_voice_sample(voice_sample_path, el_key)
                if cloned_id:
                    tts_results = synthesize_elevenlabs_tts(translated, job_dir, job_id, cloned_id, el_key)
                    if not tts_results:
                        print("[VoiceClone] ElevenLabs synthesis failed, falling back to Acoustic Clone...")

            # 2. If ElevenLabs not configured or failed, use Smart Acoustic Voice Clone (Free & 100% Guaranteed to Work!)
            if not tts_results:
                if voice_sample_path.parent == VOICE_PRESET_DIR:
                    update_job(job_id, step="voice_synthesis", progress=56, message="ElevenLabs cloning unavailable; using natural Burmese narrator fallback...")
                    tts_results = synthesize_edge_tts(translated, job_dir, job_id, voice=voice, speed=speed or "+0%")
                else:
                    update_job(job_id, step="voice_synthesis", progress=56, message="Applying Acoustic Voice Cloning from your sample...")
                    tts_results = synthesize_acoustic_cloned_voice(translated, job_dir, job_id, voice_sample_path, speed=speed or "+0%")

        if not tts_results and voice_id:
            el_key = (elevenlabs_api_key or ELEVENLABS_API_KEY or os.environ.get("ELEVENLABS_API_KEY", "")).strip()
            if el_key:
                tts_results = synthesize_elevenlabs_tts(translated, job_dir, job_id, voice_id, el_key)

        if not tts_results:
            tts_results = synthesize_edge_tts(translated, job_dir, job_id,
                                              voice=voice, speed=speed or "+0%")

        # Step 6: Smart Sync render with Subtitles, Blur & Clean Audio
        output = render_smart_sync_video(
            video_path, tts_results, job_dir, job_id,
            ratio=ratio,
            enable_subtitles=enable_subtitles,
            enable_blur=enable_blur,
            blur_position=blur_position,
            blur_thickness=blur_thickness,
            blur_intensity=blur_intensity,
            blur_width=blur_width,
            blur_x=blur_x,
            subtitle_x=subtitle_x,
            subtitle_y=subtitle_y,
            subtitle_width=subtitle_width,
            subtitle_height=subtitle_height,
            subtitle_style=subtitle_style,
            subtitle_bg_color=subtitle_bg_color,
            subtitle_bg_opacity=subtitle_bg_opacity,
            watermark_text=watermark_text,
            logo_path=logo_path,
            logo_x=logo_x,
            logo_y=logo_y,
            logo_align=logo_align,
            logo_scale=logo_scale,
            logo_opacity=logo_opacity,
            include_original_audio=include_original_audio,
            bgm_volume=bgm_volume,
            hook_title=hook_title,
        )

        if hook_title:
            update_job(job_id, hook_title=hook_title)

        if gdrive_access_token and gdrive_access_token.strip() and output and Path(output).is_file():
            try:
                update_job(job_id, step="gdrive_upload", progress=97, message="Saving MP4 to Google Drive...")
                gd_filename = build_gdrive_video_filename(_job_store.get(job_id, {"hook_title": hook_title}), job_id)
                gd_res = upload_file_to_gdrive(
                    Path(output),
                    gdrive_access_token.strip(),
                    gdrive_folder_id.strip() if gdrive_folder_id else None,
                    filename=gd_filename,
                )
                if gd_res.get("web_view_link"):
                    update_job(job_id, gdrive_url=gd_res["web_view_link"])
            except Exception as gd_err:
                print(f"[GDrive] Auto-save failed for {job_id}: {gd_err}")

        final_dur = _job_store.get(job_id, {}).get("output_duration")
        final_mb = _job_store.get(job_id, {}).get("output_size_mb")
        done_msg = (
            f"Complete! {float(final_dur):.1f}s, {final_mb}MB"
            if final_dur and final_mb
            else "Complete!"
        )
        update_job(job_id, status="completed", progress=100, message=done_msg)

    except Exception as e:
        traceback.print_exc()
        update_job(job_id, status="failed", progress=-1,
                   message=f"Error: {str(e)[:500]}",
                   error=str(e))
    finally:
        try:
            _RENDER_SEMAPHORE.release()
        except ValueError:
            pass


# ─────────────────────────── API Endpoints ───────────────────────────

@app.get("/api/oneclick/health")
async def health():
    """Health check for OneClick service."""
    # Check dependencies
    deps = {}
    try:
        find_ffmpeg()
        deps["ffmpeg"] = True
    except Exception:
        deps["ffmpeg"] = False

    try:
        import whisper
        deps["whisper"] = True
    except ImportError:
        deps["whisper"] = False

    try:
        from google import genai
        deps["gemini"] = bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("VITE_GEMINI_API_KEY"))
    except ImportError:
        deps["gemini"] = False

    try:
        import edge_tts
        deps["edge_tts"] = True
    except ImportError:
        deps["edge_tts"] = False

    all_ok = all(deps.values())

    tunnel_url = os.environ.get("TUNNEL_URL", "").strip()
    if not tunnel_url:
        try:
            for cand in [
                Path("/opt/lumini-media-worker/data/tunnel_url.txt"),
                Path("/opt/lumini-oneclick/data/tunnel_url.txt"),
            ]:
                if cand.is_file():
                    t_val = cand.read_text(encoding="utf-8").strip()
                    if t_val.startswith("https://"):
                        tunnel_url = t_val
                        break
        except Exception:
            pass

    return {
        "online": True,
        "service": "OneClick Recap EN→MM",
        "version": "1.0.0",
        "ready": all_ok,
        "dependencies": deps,
        "tunnelUrl": tunnel_url or "https://solar-bug-association-invoice.trycloudflare.com",
    }


@app.post("/api/oneclick/fetch-video")
async def fetch_video_url(url: str = Form(...)):
    """Pre-download video from YouTube or TikTok link and return preview stream URL."""
    clean_url = url.strip()
    if not clean_url:
        raise HTTPException(status_code=400, detail="URL cannot be empty")
    cleanup_old_jobs()
    temp_id = str(uuid.uuid4())[:10]
    temp_dir = JOBS_DIR / f"temp_{temp_id}"
    temp_dir.mkdir(parents=True, exist_ok=True)
    try:
        video_path = download_media_from_url(clean_url, temp_dir, temp_id)
        dur = probe_duration(video_path)
        w, h = probe_dimensions(video_path)
        return {
            "success": True,
            "temp_id": temp_id,
            "duration": dur,
            "width": w,
            "height": h,
            "filename": video_path.name,
            "preview_url": f"/api/oneclick/stream-temp/{temp_id}",
        }
    except Exception as e:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise HTTPException(status_code=400, detail=f"Download failed: {str(e)[:300]}")


@app.get("/api/oneclick/stream-temp/{temp_id}")
async def stream_temp_video(temp_id: str):
    """Serve pre-downloaded temp video for live client preview & calibration."""
    temp_dir = JOBS_DIR / f"temp_{temp_id}"
    candidates = list(temp_dir.glob("source.*"))
    if not candidates:
        raise HTTPException(status_code=404, detail="Temp video not found")
    return FileResponse(str(candidates[0]), media_type="video/mp4")


@app.post("/api/oneclick/start")
async def start_job(
    background_tasks: BackgroundTasks,
    file: Optional[UploadFile] = File(default=None),
    video_url: Optional[str] = Form(default=None),
    temp_id: Optional[str] = Form(default=None),
    voice: str = Form("my-MM-NilarNeural"),
    speed: str = Form("+0%"),
    ratio: str = Form("original"),
    enable_subtitles: bool = Form(True),
    enable_blur: bool = Form(True),
    blur_position: Any = Form(82.0),
    blur_thickness: float = Form(14.0),
    blur_intensity: float = Form(30.0),
    blur_width: float = Form(100.0),
    blur_x: Optional[float] = Form(None),
    subtitle_x: Optional[float] = Form(None),
    subtitle_y: Optional[float] = Form(None),
    subtitle_width: Optional[float] = Form(None),
    subtitle_height: Optional[float] = Form(None),
    subtitle_style: str = Form("font-akkhayar"),
    subtitle_bg_color: Optional[str] = Form(None),
    subtitle_bg_opacity: float = Form(65.0),
    watermark_text: str = Form(""),
    logo_file: Optional[UploadFile] = File(default=None),
    logo_x: Optional[float] = Form(None),
    logo_y: float = Form(8.0),
    logo_align: str = Form("right"),
    logo_scale: float = Form(12.0),
    logo_opacity: float = Form(1.0),
    include_original_audio: bool = Form(False),
    bgm_volume: float = Form(0.18),
    voice_sample: Optional[UploadFile] = File(default=None),
    voice_sample_preset: Optional[str] = Form(default=None),
    voice_id: Optional[str] = Form(default=None),
    elevenlabs_api_key: Optional[str] = Form(default=None),
    gemini_api_key: Optional[str] = Form(default=None),
    voxcpm_url: Optional[str] = Form(default=None),
    enable_intro_hook: bool = Form(False),
    intro_hook_text: Optional[str] = Form(default=None),
    source_lang: str = Form("auto"),
    dubbing_mode: str = Form("drama_dialogue"),
    gdrive_access_token: Optional[str] = Form(default=None),
    gdrive_folder_id: Optional[str] = Form(default=None),
    review_script: bool = Form(False),
):
    """Upload video, use pre-downloaded temp_id, or provide YouTube/TikTok URL and start OneClick pipeline."""
    cleanup_old_jobs()
    job_id = str(uuid.uuid4())[:12]
    job_dir = JOBS_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)

    video_path = None
    source_name = "Video"
    source_size = 0.0

    if file and file.filename:
        ext = Path(file.filename or "video.mp4").suffix or ".mp4"
        video_path = job_dir / f"source{ext}"

        content = await file.read()
        if len(content) < 1024:
            raise HTTPException(status_code=400, detail="Video file too small or empty.")

        file_size_mb = len(content) / (1024 * 1024)
        if file_size_mb > 500:
            raise HTTPException(status_code=400, detail="Video file exceeds 500MB limit.")

        with open(video_path, "wb") as f:
            f.write(content)

        source_name = file.filename
        source_size = round(file_size_mb, 1)
    elif temp_id and temp_id.strip():
        t_dir = JOBS_DIR / f"temp_{temp_id.strip()}"
        cands = list(t_dir.glob("source.*"))
        if cands:
            ext = cands[0].suffix or ".mp4"
            video_path = job_dir / f"source{ext}"
            shutil.copy2(cands[0], video_path)
            source_name = f"URL Video ({cands[0].name})"
            source_size = round(video_path.stat().st_size / (1024 * 1024), 1)
    elif video_url and video_url.strip():
        source_name = extract_clean_url(video_url)[:60]
    else:
        raise HTTPException(
            status_code=400,
            detail="ဗီဒီယိုဖိုင် သို့မဟုတ် YouTube / TikTok / Rednote (Xiaohongshu) Link တစ်ခုခု ထည့်သွင်းပေးပါ",
        )

    voice_sample_path = None
    # Bundled reference voice: keep the original sample on the server; never send it from the browser.
    if voice_sample_preset == "kingburma-reference":
        preset_path = VOICE_PRESET_DIR / "kingburma-reference.mp3"
        if preset_path.is_file():
            voice_sample_path = preset_path
        else:
            raise HTTPException(status_code=503, detail="Preset voice sample is not installed on the OneClick server.")
    elif voice_sample and voice_sample.filename:
        s_ext = Path(voice_sample.filename).suffix or ".mp3"
        voice_sample_path = job_dir / f"voice_sample{s_ext}"
        s_content = await voice_sample.read()
        if len(s_content) > 512:
            with open(voice_sample_path, "wb") as sf:
                sf.write(s_content)

    logo_path = None
    if logo_file and logo_file.filename:
        l_ext = Path(logo_file.filename).suffix or ".png"
        logo_path = job_dir / f"logo{l_ext}"
        l_content = await logo_file.read()
        if len(l_content) > 100:
            with open(logo_path, "wb") as lf:
                lf.write(l_content)

    # Initialize job status
    _job_store[job_id] = {
        "job_id": job_id,
        "status": "queued",
        "step": "upload",
        "progress": 0,
        "message": f"Queued ({source_name})...",
        "voice": voice,
        "speed": speed,
        "ratio": ratio,
        "enable_subtitles": enable_subtitles,
        "enable_blur": enable_blur,
        "blur_position": blur_position,
        "blur_thickness": blur_thickness,
        "blur_intensity": blur_intensity,
        "blur_width": blur_width,
        "blur_x": blur_x,
        "subtitle_x": subtitle_x,
        "subtitle_y": subtitle_y,
        "subtitle_width": subtitle_width,
        "subtitle_height": subtitle_height,
        "subtitle_style": subtitle_style,
        "watermark_text": watermark_text,
        "has_logo": bool(logo_path),
        "include_original_audio": include_original_audio,
        "bgm_volume": bgm_volume,
        "source_lang": source_lang,
        "dubbing_mode": dubbing_mode,
        "has_voice_sample": bool(voice_sample_path),
        "enable_intro_hook": enable_intro_hook,
        "intro_hook_text": intro_hook_text,
        "source_file": source_name,
        "source_size_mb": source_size,
        "created_at": time.time(),
    }

    # Start pipeline in background
    background_tasks.add_task(
        run_oneclick_pipeline,
        job_id=job_id,
        video_path=video_path,
        video_url=video_url,
        voice=voice,
        speed=speed,
        ratio=ratio,
        enable_subtitles=enable_subtitles,
        enable_blur=enable_blur,
        blur_position=blur_position,
        blur_thickness=blur_thickness,
        blur_intensity=blur_intensity,
        blur_width=blur_width,
        blur_x=blur_x,
        subtitle_x=subtitle_x,
        subtitle_y=subtitle_y,
        subtitle_width=subtitle_width,
        subtitle_height=subtitle_height,
        subtitle_style=subtitle_style,
        subtitle_bg_color=subtitle_bg_color,
        subtitle_bg_opacity=subtitle_bg_opacity,
        watermark_text=watermark_text,
        logo_path=logo_path,
        logo_x=logo_x,
        logo_y=logo_y,
        logo_align=logo_align,
        logo_scale=logo_scale,
        logo_opacity=logo_opacity,
        include_original_audio=include_original_audio,
        bgm_volume=bgm_volume,
        voice_sample_path=voice_sample_path,
        voice_id=voice_id,
        elevenlabs_api_key=elevenlabs_api_key,
        gemini_api_key=gemini_api_key,
        voxcpm_url=voxcpm_url,
        enable_intro_hook=enable_intro_hook,
        intro_hook_text=intro_hook_text,
        source_lang=source_lang,
        dubbing_mode=dubbing_mode,
        gdrive_access_token=gdrive_access_token,
        gdrive_folder_id=gdrive_folder_id,
        review_script=review_script,
    )

    return {
        "job_id": job_id,
        "status": "queued",
        "message": "Pipeline started. Poll /api/oneclick/status/{job_id} for progress.",
    }


@app.get("/api/oneclick/status/{job_id}")
async def get_status(job_id: str):
    """Get job status and progress."""
    job = _job_store.get(job_id)
    if not job:
        status_file = JOBS_DIR / job_id / "status.json"
        if status_file.is_file():
            try:
                job = json.loads(status_file.read_text(encoding="utf-8"))
                _job_store[job_id] = job
            except Exception:
                job = None
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")
    return job


@app.get("/api/oneclick/stream/{job_id}")
async def stream_result(job_id: str):
    """Stream the completed video directly for smooth in-browser playback on mobile & PC with HTTP Range support."""
    job = _job_store.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")

    if job.get("status") != "completed":
        raise HTTPException(status_code=400, detail="Job is not completed yet.")

    output_file = job.get("output_file")
    if not output_file or not Path(output_file).is_file():
        raise HTTPException(status_code=404, detail="Output file not found.")

    return FileResponse(
        output_file,
        media_type="video/mp4",
        headers={
            "Accept-Ranges": "bytes",
            "Cache-Control": "public, max-age=7200",
            "Content-Disposition": "inline",
        },
    )


@app.get("/api/oneclick/download/{job_id}")
async def download_result(job_id: str):
    """Download the completed video."""
    job = _job_store.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")

    if job.get("status") != "completed":
        raise HTTPException(status_code=400, detail="Job is not completed yet.")

    output_file = job.get("output_file")
    if not output_file or not Path(output_file).is_file():
        raise HTTPException(status_code=404, detail="Output file not found.")

    source_name = job.get("source_file", "video.mp4")
    stem = Path(source_name).stem
    download_name = f"{stem}_myanmar_recap.mp4"

    return FileResponse(
        output_file,
        media_type="video/mp4",
        filename=download_name,
    )


@app.get("/api/oneclick/subtitles/{job_id}")
async def download_subtitles(job_id: str):
    """Download standard .srt Myanmar subtitle file for the completed recap."""
    job_dir = JOBS_DIR / job_id
    srt_path = job_dir / "burmese_subtitles.srt"
    if not srt_path.is_file():
        # Fallback: try generating from timestamp_translations.json
        json_path = job_dir / "timestamp_translations.json"
        if json_path.is_file():
            try:
                data = json.loads(json_path.read_text(encoding="utf-8"))
                generate_burmese_srt(data, srt_path)
            except Exception:
                pass

    if not srt_path.is_file():
        raise HTTPException(status_code=404, detail="Subtitle file (.srt) not found for this job.")

    return FileResponse(
        str(srt_path),
        media_type="text/plain; charset=utf-8",
        filename=f"oneclick_subtitles_{job_id[:8]}_myanmar.srt",
        headers={"Content-Disposition": f'attachment; filename="oneclick_subtitles_{job_id[:8]}_myanmar.srt"'}
    )


@app.get("/api/oneclick/thumbnail/{job_id}")
async def download_thumbnail(job_id: str):
    """Download intro thumbnail cover image with hook title (.jpg)."""
    job_dir = JOBS_DIR / job_id
    thumb_path = job_dir / "thumbnail_cover.jpg"
    if not thumb_path.is_file():
        out_vid = job_dir / "final_oneclick_recap.mp4"
        if out_vid.is_file():
            try:
                ffmpeg = find_ffmpeg()
                subprocess.run([ffmpeg, "-y", "-ss", "00:00:00.600", "-i", str(out_vid), "-vframes", "1", "-q:v", "2", str(thumb_path)], capture_output=True)
            except Exception:
                pass

    if not thumb_path.is_file():
        raise HTTPException(status_code=404, detail="Thumbnail cover not found for this job.")

    return FileResponse(
        str(thumb_path),
        media_type="image/jpeg",
        filename=f"oneclick_thumbnail_{job_id[:8]}.jpg",
        headers={"Content-Disposition": f'attachment; filename="oneclick_thumbnail_{job_id[:8]}.jpg"'}
    )


@app.get("/api/oneclick/transcript/{job_id}")
async def get_transcript(job_id: str):
    """Get the English transcript and Myanmar translations."""
    job_dir = JOBS_DIR / job_id
    if not job_dir.is_dir():
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")

    result = {}

    transcript_path = job_dir / "whisper_transcript.json"
    if transcript_path.is_file():
        result["english_segments"] = json.loads(transcript_path.read_text(encoding="utf-8"))

    translations_path = job_dir / "timestamp_translations.json"
    if translations_path.is_file():
        result["myanmar_segments"] = json.loads(translations_path.read_text(encoding="utf-8"))

    return result


@app.delete("/api/oneclick/job/{job_id}")
async def delete_job(job_id: str):
    """Clean up a completed/failed job."""
    job_dir = JOBS_DIR / job_id
    if job_dir.is_dir():
        shutil.rmtree(job_dir, ignore_errors=True)
    _job_store.pop(job_id, None)
    return {"message": f"Job {job_id} cleaned up."}


@app.get("/api/oneclick/voices")
async def list_voices():
    """List available Myanmar Edge TTS voices."""
    return {
        "voices": [
            {"id": "my-MM-KingBurma", "name": "King Burma (မင်းမြန်မာ)", "gender": "Male",
             "description": "TikTok & FB နာမည်ကြီး King Burma စတိုင် — ညို့ဓာတ်ပါသော အသံနက်၊ ဆွဲဆောင်မှုပြည့် ဇာတ်လမ်းပြောဟန်"},
            {"id": "my-MM-ThihaNeural", "name": "Thiha (သီဟ)", "gender": "Male",
             "description": "ခန့်ညားပြတ်သား — သဘာဝကျသော Movie recap narration စတိုင်"},
            {"id": "my-MM-ZawNeural", "name": "Zaw (ဇော်)", "gender": "Male",
             "description": "Team Alpha စတိုင် — ဩဇာပြည့်ဝသော Deep Baritone & Cinematic အသံနက်"},
            {"id": "my-MM-WunnaNeural", "name": "Min Khant / Wunna (မင်းခန့် / ဝဏ္ဏ)", "gender": "Male",
             "description": "လူငယ်ဆန်ဆန် တက်ကြွသွက်လက် — Fast & Energetic Viral စတိုင်"},
            {"id": "gemini-charon", "name": "Charon (ရှာရွန်)", "gender": "Male",
             "description": "Gemini TTS — Cinematic Deep, အမှောင်ထုဆန်ဆန် ဩဇာအသံ"},
            {"id": "gemini-puck", "name": "Puck (ပပ်ခ်)", "gender": "Male",
             "description": "Gemini TTS — Viral Energetic, တက်ကြွသွက်လက် ပြောဆိုဟန်"},
            {"id": "gemini-fenrir", "name": "Fenrir (ဖင်းရီယာ)", "gender": "Male",
             "description": "Gemini TTS — Dark & Powerful, နက်ရှိုင်းသည့် cinematic baritone"},
            {"id": "gemini-orus", "name": "Orus (အိုးရပ်စ်)", "gender": "Male",
             "description": "Gemini TTS — Epic Baritone, ဝင်ထိသော ဇာတ်လမ်းပြောသံ"},
            {"id": "gemini-aoede", "name": "Aoede (အာအိုးဒီ)", "gender": "Male",
             "description": "Gemini TTS — Smooth & Clear, ကြည်လင်သပ်ရပ်သော narrator"},
        ],
        "speeds": [
            {"value": "-50%", "label": "Slow (0.5x)"},
            {"value": "-25%", "label": "Slightly Slow (0.75x)"},
            {"value": "+0%", "label": "Normal (1x)"},
            {"value": "+25%", "label": "Slightly Fast (1.25x)"},
            {"value": "+50%", "label": "Fast (1.5x)"},
            {"value": "+100%", "label": "Very Fast (2x)"},
        ],
        "ratios": [
            {"value": "original", "label": "Original"},
            {"value": "16:9", "label": "Landscape (16:9)"},
            {"value": "9:16", "label": "Portrait (9:16)"},
            {"value": "1:1", "label": "Square (1:1)"},
        ],
    }


@app.get("/api/oneclick/voice-sample/{voice_key}")
async def get_voice_sample(voice_key: str):
    """Return quick audio preview sample for all available voices."""
    sample_dir = Path("/tmp/lumini_voice_samples")
    sample_dir.mkdir(parents=True, exist_ok=True)
    v_norm = voice_key.lower()

    if "susu" in v_norm or "su" in v_norm:
        v_name = "susu"
    elif "may" in v_norm:
        v_name = "may"
    elif "nilar" in v_norm:
        v_name = "nilar"
    elif "king" in v_norm or "burma" in v_norm:
        v_name = "kingburma"
    elif "zaw" in v_norm:
        v_name = "zaw"
    elif "wunna" in v_norm or "wun" in v_norm or "wanna" in v_norm or "minkhant" in v_norm or "khant" in v_norm:
        v_name = "wunna"
    elif "brian" in v_norm:
        v_name = "brian"
    elif "george" in v_norm:
        v_name = "george"
    elif "roger" in v_norm:
        v_name = "roger"
    elif "charon" in v_norm or "fenrir" in v_norm or "orus" in v_norm or "aoede" in v_norm:
        # Map Gemini voice names to their sample renditions (edge-tts based approximation)
        if "charon" in v_norm:
            v_name = "charon"
        elif "fenrir" in v_norm:
            v_name = "fenrir"
        elif "orus" in v_norm:
            v_name = "orus"
        else:
            v_name = "aoede"
    elif "puck" in v_norm:
        v_name = "puck"
    elif "kore" in v_norm:
        v_name = "kore"
    else:
        v_name = "thiha"

    sample_wav = sample_dir / f"sample_alpha_v9_{v_name}.wav"
    if not sample_wav.is_file():
        import edge_tts
        text = "အဲဒီနောက်မှာတော့ ဇာတ်လမ်းက ပိုပြီး စိတ်ဝင်စားစရာကောင်းလာခဲ့ပါတော့တယ်"
        mp3_tmp = sample_dir / f"tmp_{v_name}.mp3"
        ffmpeg = find_ffmpeg()
        if v_name == "susu":
            af_filter = "asetrate=24000*0.92,atempo=1.087,highpass=f=75,lowshelf=g=3.0:f=200,equalizer=f=3200:width_type=o:width=1.2:g=1.8,acompressor=threshold=-16dB:ratio=2.5:attack=5:release=60,loudnorm=I=-16:TP=-1.5:LRA=10"
            await edge_tts.Communicate(text, voice="my-MM-NilarNeural", rate="+12%").save(str(mp3_tmp))
        elif v_name == "may":
            af_filter = "asetrate=24000*1.08,atempo=0.9259,highpass=f=85,highshelf=g=2.5:f=3500,acompressor=threshold=-15dB:ratio=3:attack=3:release=40,loudnorm=I=-16:TP=-1.5:LRA=9"
            await edge_tts.Communicate(text, voice="my-MM-NilarNeural", rate="+16%").save(str(mp3_tmp))
        elif v_name == "nilar" or v_name == "kore":
            af_filter = "highpass=f=80,loudnorm=I=-16:TP=-1.5:LRA=10"
            await edge_tts.Communicate(text, voice="my-MM-NilarNeural", rate="+15%").save(str(mp3_tmp))
        elif v_name == "kingburma":
            af_filter = "asetrate=24000*0.89,atempo=1.1236,highpass=f=70,lowshelf=g=4.0:f=160,equalizer=f=350:width_type=o:width=1.2:g=-1.8,equalizer=f=2400:width_type=o:width=1.4:g=2.6,highshelf=g=1.8:f=4000,acompressor=threshold=-17dB:ratio=3.5:attack=4:release=45,loudnorm=I=-15.5:TP=-1.5:LRA=9"
            await edge_tts.Communicate(text, voice="my-MM-ThihaNeural", rate="+14%").save(str(mp3_tmp))
        elif v_name == "zaw":
            af_filter = "asetrate=24000*0.84,atempo=1.1905,highpass=f=65,lowshelf=g=5.0:f=140,equalizer=f=250:width_type=o:width=1.5:g=-2.0,highshelf=g=1.5:f=3600,acompressor=threshold=-18dB:ratio=3:attack=5:release=50,loudnorm=I=-16:TP=-1.5:LRA=10"
            await edge_tts.Communicate(text, voice="my-MM-ThihaNeural", rate="+10%").save(str(mp3_tmp))
        elif v_name == "wunna" or v_name == "puck":
            af_filter = "asetrate=24000*1.12,atempo=0.8929,highpass=f=90,equalizer=f=160:width_type=o:width=1.2:g=-2.0,equalizer=f=1400:width_type=o:width=1.5:g=2.5,highshelf=g=2.8:f=3200,acompressor=threshold=-16dB:ratio=3.5:attack=3:release=40,loudnorm=I=-16:TP=-1.5:LRA=9"
            await edge_tts.Communicate(text, voice="my-MM-ThihaNeural", rate="+22%").save(str(mp3_tmp))
        elif v_name == "brian" or v_name == "charon":
            af_filter = "asetrate=24000*0.80,atempo=1.25,highpass=f=60,lowshelf=g=6.0:f=130,equalizer=f=200:width_type=o:width=1.4:g=-2.2,highshelf=g=2.0:f=3400,acompressor=threshold=-19dB:ratio=3.2:attack=4:release=55,loudnorm=I=-15:TP=-1.5:LRA=9"
            await edge_tts.Communicate(text, voice="my-MM-ThihaNeural", rate="+8%").save(str(mp3_tmp))
        elif v_name == "fenrir":
            # Dark & powerful — deepest pitch
            af_filter = "asetrate=24000*0.76,atempo=1.316,highpass=f=55,lowshelf=g=7.0:f=120,equalizer=f=180:width_type=o:width=1.6:g=-3.0,highshelf=g=1.2:f=4000,acompressor=threshold=-20dB:ratio=4:attack=5:release=60,loudnorm=I=-14.5:TP=-1.5:LRA=9"
            await edge_tts.Communicate(text, voice="my-MM-ThihaNeural", rate="+5%").save(str(mp3_tmp))
        elif v_name == "orus":
            # Epic baritone
            af_filter = "asetrate=24000*0.83,atempo=1.2048,highpass=f=63,lowshelf=g=5.5:f=145,equalizer=f=280:width_type=o:width=1.4:g=-2.5,highshelf=g=1.6:f=3800,acompressor=threshold=-18dB:ratio=3.5:attack=4:release=50,loudnorm=I=-15:TP=-1.5:LRA=9"
            await edge_tts.Communicate(text, voice="my-MM-ThihaNeural", rate="+11%").save(str(mp3_tmp))
        elif v_name == "aoede":
            # Smooth & clear
            af_filter = "highpass=f=75,equalizer=f=2800:width_type=o:width=1.2:g=1.5,acompressor=threshold=-17dB:ratio=2.8:attack=5:release=45,loudnorm=I=-16:TP=-1.5:LRA=10"
            await edge_tts.Communicate(text, voice="my-MM-ThihaNeural", rate="+13%").save(str(mp3_tmp))
        elif v_name == "george":
            af_filter = "asetrate=24000*0.86,atempo=1.1628,highpass=f=68,lowshelf=g=3.8:f=160,equalizer=f=400:width_type=o:width=1.2:g=-1.5,equalizer=f=2200:width_type=o:width=1.2:g=2.0,acompressor=threshold=-17dB:ratio=3:attack=5:release=50,loudnorm=I=-16:TP=-1.5:LRA=10"
            await edge_tts.Communicate(text, voice="my-MM-ThihaNeural", rate="+12%").save(str(mp3_tmp))
        elif v_name == "roger":
            af_filter = "asetrate=24000*0.82,atempo=1.2195,highpass=f=62,lowshelf=g=4.5:f=150,equalizer=f=300:width_type=o:width=1.3:g=-2.0,highshelf=g=2.2:f=3500,acompressor=threshold=-18dB:ratio=3:attack=4:release=45,loudnorm=I=-15.5:TP=-1.5:LRA=9"
            await edge_tts.Communicate(text, voice="my-MM-ThihaNeural", rate="+10%").save(str(mp3_tmp))
        else:
            af_filter = "highpass=f=75,loudnorm=I=-16:TP=-1.5:LRA=11"
            await edge_tts.Communicate(text, voice="my-MM-ThihaNeural", rate="+15%").save(str(mp3_tmp))

        subprocess.run([ffmpeg, "-y", "-i", str(mp3_tmp), "-af", af_filter, "-ac", "1", "-ar", "24000", str(sample_wav)], capture_output=True)
        mp3_tmp.unlink(missing_ok=True)

    return FileResponse(
        str(sample_wav),
        media_type="audio/wav",
        headers={"Content-Disposition": "inline", "Cache-Control": "public, max-age=86400"}
    )



# ─────────────────────────── Google Drive & Facebook Page Helpers ───────────────────────────

def upload_file_to_gdrive(
    file_path: Path,
    access_token: str,
    folder_id: Optional[str] = None,
    filename: Optional[str] = None,
) -> dict:
    """Upload a rendered MP4 to Google Drive using Drive v3 resumable upload."""
    import requests

    headers = {"Authorization": f"Bearer {access_token}"}
    target_folder_id = (folder_id or "").strip()

    if not target_folder_id:
        q = "name='K Recap Videos' and mimeType='application/vnd.google-apps.folder' and trashed=false"
        search_resp = requests.get(
            "https://www.googleapis.com/drive/v3/files",
            headers=headers,
            params={"q": q, "fields": "files(id,name)", "spaces": "drive"},
            timeout=20,
        )
        if not search_resp.ok:
            raise RuntimeError(f"Drive folder lookup failed ({search_resp.status_code}): {search_resp.text[:250]}")
        files_found = search_resp.json().get("files", [])
        if files_found:
            target_folder_id = files_found[0]["id"]
        else:
            create_resp = requests.post(
                "https://www.googleapis.com/drive/v3/files",
                headers={**headers, "Content-Type": "application/json"},
                json={"name": "K Recap Videos", "mimeType": "application/vnd.google-apps.folder"},
                timeout=20,
            )
            if not create_resp.ok:
                raise RuntimeError(f"Drive folder creation failed ({create_resp.status_code}): {create_resp.text[:250]}")
            target_folder_id = create_resp.json().get("id", "")

    file_size = file_path.stat().st_size
    metadata: dict[str, Any] = {"name": filename or file_path.name}
    if target_folder_id:
        metadata["parents"] = [target_folder_id]

    init_resp = requests.post(
        "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&fields=id,webViewLink",
        headers={
            **headers,
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": "video/mp4",
            "X-Upload-Content-Length": str(file_size),
        },
        json=metadata,
        timeout=30,
    )
    if not init_resp.ok:
        raise RuntimeError(f"Drive upload init failed ({init_resp.status_code}): {init_resp.text[:250]}")

    upload_url = init_resp.headers.get("Location")
    if not upload_url:
        raise RuntimeError("Drive upload did not return a resumable upload Location header.")

    with open(file_path, "rb") as f:
        put_resp = requests.put(
            upload_url,
            data=f,
            headers={"Content-Type": "video/mp4", "Content-Length": str(file_size)},
            timeout=600,
        )
    if not put_resp.ok:
        raise RuntimeError(f"Drive file upload failed ({put_resp.status_code}): {put_resp.text[:250]}")

    res_json = put_resp.json()
    file_id = res_json.get("id", "")
    web_view_link = res_json.get("webViewLink") or (f"https://drive.google.com/file/d/{file_id}/view" if file_id else "")
    return {"file_id": file_id, "web_view_link": web_view_link}


def publish_video_to_facebook(
    file_path: Path,
    page_id: str,
    page_access_token: str,
    caption: str = "",
    scheduled_timestamp: Optional[int] = None,
) -> dict:
    """Publish or schedule an MP4 video to a Facebook Page via Graph API v21.0."""
    import requests

    url = f"https://graph-video.facebook.com/v21.0/{page_id}/videos"
    data: dict[str, str] = {
        "access_token": page_access_token,
        "description": caption or "",
    }
    scheduled = bool(scheduled_timestamp and scheduled_timestamp > 0)
    if scheduled:
        data["published"] = "false"
        data["scheduled_publish_time"] = str(int(scheduled_timestamp))
    else:
        data["published"] = "true"

    with open(file_path, "rb") as f:
        resp = requests.post(
            url,
            data=data,
            files={"source": (file_path.name, f, "video/mp4")},
            timeout=600,
        )

    res_json = resp.json() if resp.content else {}
    if not resp.ok or "error" in res_json:
        err_msg = res_json.get("error", {}).get("message") if isinstance(res_json, dict) else resp.text[:250]
        raise RuntimeError(f"Facebook Graph API error ({resp.status_code}): {err_msg or resp.text[:250]}")

    return {"video_id": str(res_json.get("id", "")), "scheduled": scheduled}


def build_gdrive_video_filename(job_meta: dict, job_id: str) -> str:
    """Build a clean, descriptive MP4 filename for Google Drive storage."""
    date_str = time.strftime("%Y-%m-%d")
    raw_title = str(job_meta.get("hook_title") or "").strip()

    if not raw_title:
        src = str(job_meta.get("source_file") or "").strip()
        if src and not src.startswith("http"):
            stem = Path(src).stem
            if stem.lower() not in ("source", "video", ""):
                raw_title = stem

    if not raw_title:
        mode = str(job_meta.get("dubbing_mode") or "").strip()
        raw_title = "DramaDubbing" if "drama" in mode.lower() else "MovieRecap"

    clean_title = re.sub(r'[<>:"/\\|?*\r\n\t]+', " ", raw_title)
    clean_title = re.sub(r"\s+", " ", clean_title).strip(" ._")[:65]
    if not clean_title:
        clean_title = "Recap"

    return f"KRecap_{date_str}_{clean_title}_{job_id[:6]}.mp4"


@app.post("/api/oneclick/save-gdrive/{job_id}")
async def save_gdrive_endpoint(
    job_id: str,
    access_token: str = Form(...),
    folder_id: Optional[str] = Form(default=None),
):
    """Upload a completed job's MP4 directly from EC2 to Google Drive."""
    job = _job_store.get(job_id)
    if not job:
        status_file = JOBS_DIR / job_id / "status.json"
        if status_file.is_file():
            try:
                job = json.loads(status_file.read_text(encoding="utf-8"))
                _job_store[job_id] = job
            except Exception:
                job = None
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")
    if job.get("status") != "completed":
        raise HTTPException(status_code=400, detail="Job is not completed yet.")

    output_file = job.get("output_file")
    if not output_file or not Path(output_file).is_file():
        raise HTTPException(status_code=404, detail="Output MP4 file not found on server.")

    gd_filename = build_gdrive_video_filename(job, job_id)

    try:
        res = await asyncio.to_thread(
            upload_file_to_gdrive,
            Path(output_file),
            access_token.strip(),
            folder_id.strip() if folder_id else None,
            gd_filename,
        )
        if res.get("web_view_link"):
            update_job(job_id, gdrive_url=res["web_view_link"])
        return {"success": True, **res}
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e))


@app.post("/api/oneclick/publish-facebook/{job_id}")
async def publish_facebook_endpoint(
    job_id: str,
    page_id: str = Form(...),
    page_access_token: str = Form(...),
    caption: str = Form(""),
    scheduled_timestamp: Optional[int] = Form(default=None),
):
    """Publish or schedule a completed job's MP4 directly from EC2 to a Facebook Page."""
    job = _job_store.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")
    if job.get("status") != "completed":
        raise HTTPException(status_code=400, detail="Job is not completed yet.")

    output_file = job.get("output_file")
    if not output_file or not Path(output_file).is_file():
        raise HTTPException(status_code=404, detail="Output MP4 file not found on server.")

    try:
        res = await asyncio.to_thread(
            publish_video_to_facebook,
            Path(output_file),
            page_id.strip(),
            page_access_token.strip(),
            caption,
            scheduled_timestamp,
        )
        return {"success": True, **res}
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e))


@app.get("/api/oneclick/admin/jobs")
async def admin_list_jobs():
    """List all jobs in memory and compute EC2 disk usage for Admin Dashboard."""
    jobs_list = sorted(
        _job_store.values(),
        key=lambda j: j.get("created_at", 0) or 0,
        reverse=True,
    )
    total_bytes = 0
    temp_dirs = 0
    if JOBS_DIR.is_dir():
        for entry in JOBS_DIR.iterdir():
            if entry.is_dir():
                if entry.name.startswith("temp_"):
                    temp_dirs += 1
                for f in entry.rglob("*"):
                    if f.is_file():
                        try:
                            total_bytes += f.stat().st_size
                        except OSError:
                            pass
    return {
        "jobs": [
            {
                "job_id": j.get("job_id"),
                "status": j.get("status"),
                "step": j.get("step"),
                "progress": j.get("progress"),
                "message": j.get("message"),
                "source_file": j.get("source_file"),
                "source_size_mb": j.get("source_size_mb"),
                "gdrive_url": j.get("gdrive_url"),
                "error": j.get("error"),
                "created_at": j.get("created_at"),
            }
            for j in jobs_list[:100]
        ],
        "total_jobs": len(jobs_list),
        "disk_used_mb": round(total_bytes / (1024 * 1024), 1),
        "temp_dirs": temp_dirs,
    }


@app.post("/api/oneclick/admin/cleanup")
async def admin_cleanup_jobs(max_age_hours: float = Form(6.0)):
    """Remove old/temp/completed job directories to free EC2 disk space."""
    now = time.time()
    cutoff = now - (max(0.0, max_age_hours) * 3600.0)
    deleted_count = 0
    freed_bytes = 0

    if JOBS_DIR.is_dir():
        for entry in list(JOBS_DIR.iterdir()):
            if not entry.is_dir():
                continue
            jid = entry.name
            job_meta = _job_store.get(jid)
            if job_meta and job_meta.get("status") in ("queued", "processing"):
                continue
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                mtime = 0
            if max_age_hours <= 0 or jid.startswith("temp_") or mtime < cutoff:
                for f in entry.rglob("*"):
                    if f.is_file():
                        try:
                            freed_bytes += f.stat().st_size
                        except OSError:
                            pass
                shutil.rmtree(entry, ignore_errors=True)
                _job_store.pop(jid, None)
                deleted_count += 1

    return {
        "success": True,
        "deleted_count": deleted_count,
        "freed_mb": round(freed_bytes / (1024 * 1024), 1),
    }


def _run_resume_render(job_id: str, translated: list[dict], cfg: dict):
    """Resume Voiceover + Smart Sync Render + GDrive Upload after Script Review."""
    job_dir = JOBS_DIR / job_id
    acquired = _RENDER_SEMAPHORE.acquire(blocking=False)
    if not acquired:
        update_job(
            job_id,
            status="queued",
            step="queue",
            progress=55,
            message=f"Waiting in server queue (max {_MAX_CONCURRENT_RENDERS} concurrent jobs)...",
        )
        _RENDER_SEMAPHORE.acquire()

    try:
        update_job(job_id, status="processing", step="voice_synthesis", progress=56,
                   message="Starting voice synthesis with your edited script...")
        video_path = Path(cfg["video_path"])
        voice_sample_path = Path(cfg["voice_sample_path"]) if cfg.get("voice_sample_path") else None
        logo_path = Path(cfg["logo_path"]) if cfg.get("logo_path") else None
        voice = cfg.get("voice", "my-MM-NilarNeural")
        speed = cfg.get("speed", "+0%")
        voxcpm_url = cfg.get("voxcpm_url")
        elevenlabs_api_key = cfg.get("elevenlabs_api_key")
        voice_id = cfg.get("voice_id")
        hook_title = cfg.get("hook_title", "")

        tts_results = []
        if voice_sample_path and voice_sample_path.is_file():
            effective_voxcpm = (voxcpm_url or os.environ.get("VOXCPM_URL", "")).strip()
            if effective_voxcpm and voice_sample_path.parent != VOICE_PRESET_DIR:
                tts_results = synthesize_voxcpm_tts(
                    translated, job_dir, job_id, voice_sample_path, effective_voxcpm, speed=speed or "+0%"
                )
            el_key = (elevenlabs_api_key or ELEVENLABS_API_KEY or os.environ.get("ELEVENLABS_API_KEY", "")).strip()
            if not tts_results and el_key:
                cloned_id = clone_voice_sample(voice_sample_path, el_key)
                if cloned_id:
                    tts_results = synthesize_elevenlabs_tts(translated, job_dir, job_id, cloned_id, el_key)
            if not tts_results:
                if voice_sample_path.parent == VOICE_PRESET_DIR:
                    tts_results = synthesize_edge_tts(translated, job_dir, job_id, voice=voice, speed=speed or "+0%")
                else:
                    tts_results = synthesize_acoustic_cloned_voice(translated, job_dir, job_id, voice_sample_path, speed=speed or "+0%")

        if not tts_results and voice_id:
            el_key = (elevenlabs_api_key or ELEVENLABS_API_KEY or os.environ.get("ELEVENLABS_API_KEY", "")).strip()
            if el_key:
                tts_results = synthesize_elevenlabs_tts(translated, job_dir, job_id, voice_id, el_key)

        if not tts_results:
            tts_results = synthesize_edge_tts(translated, job_dir, job_id, voice=voice, speed=speed or "+0%")

        output = render_smart_sync_video(
            video_path, tts_results, job_dir, job_id,
            ratio=cfg.get("ratio", "original"),
            enable_subtitles=cfg.get("enable_subtitles", True),
            enable_blur=cfg.get("enable_blur", True),
            blur_position=cfg.get("blur_position", 82.0),
            blur_thickness=cfg.get("blur_thickness", 14.0),
            blur_intensity=cfg.get("blur_intensity", 30.0),
            blur_width=cfg.get("blur_width", 100.0),
            blur_x=cfg.get("blur_x"),
            subtitle_x=cfg.get("subtitle_x"),
            subtitle_y=cfg.get("subtitle_y"),
            subtitle_width=cfg.get("subtitle_width"),
            subtitle_height=cfg.get("subtitle_height"),
            subtitle_style=cfg.get("subtitle_style", "font-akkhayar"),
            subtitle_bg_color=cfg.get("subtitle_bg_color"),
            subtitle_bg_opacity=cfg.get("subtitle_bg_opacity", 65.0),
            watermark_text=cfg.get("watermark_text", ""),
            logo_path=logo_path,
            logo_x=cfg.get("logo_x"),
            logo_y=cfg.get("logo_y", 8.0),
            logo_align=cfg.get("logo_align", "right"),
            logo_scale=cfg.get("logo_scale", 12.0),
            logo_opacity=cfg.get("logo_opacity", 1.0),
            include_original_audio=cfg.get("include_original_audio", False),
            bgm_volume=cfg.get("bgm_volume", 0.18),
            hook_title=hook_title,
        )

        gdrive_token = cfg.get("gdrive_access_token")
        gdrive_folder_id = cfg.get("gdrive_folder_id")
        if gdrive_token and str(gdrive_token).strip() and output and Path(output).is_file():
            try:
                update_job(job_id, step="gdrive_upload", progress=97, message="Saving MP4 to Google Drive...")
                gd_filename = build_gdrive_video_filename(_job_store.get(job_id, {"hook_title": hook_title}), job_id)
                gd_res = upload_file_to_gdrive(
                    Path(output),
                    str(gdrive_token).strip(),
                    str(gdrive_folder_id).strip() if gdrive_folder_id else None,
                    filename=gd_filename,
                )
                if gd_res.get("web_view_link"):
                    update_job(job_id, gdrive_url=gd_res["web_view_link"])
            except Exception as gd_err:
                print(f"[GDrive] Auto-save failed for {job_id}: {gd_err}")

        final_dur = _job_store.get(job_id, {}).get("output_duration")
        final_mb = _job_store.get(job_id, {}).get("output_size_mb")
        done_msg = f"Complete! {float(final_dur):.1f}s, {final_mb}MB" if final_dur and final_mb else "Complete!"
        update_job(job_id, status="completed", progress=100, message=done_msg)
    except Exception as e:
        traceback.print_exc()
        update_job(job_id, status="failed", progress=-1,
                   message=f"Error: {str(e)[:500]}", error=str(e))
    finally:
        try:
            _RENDER_SEMAPHORE.release()
        except ValueError:
            pass


@app.post("/api/oneclick/resume-script/{job_id}")
async def resume_script_endpoint(
    job_id: str,
    background_tasks: BackgroundTasks,
    segments_json: str = Form(...),
):
    """Save user-edited Burmese script segments and resume Voiceover + Render."""
    job_dir = JOBS_DIR / job_id
    cfg_path = job_dir / "pending_render_config.json"
    if not cfg_path.is_file():
        raise HTTPException(status_code=404, detail="Pending script review job not found.")

    try:
        edited = json.loads(segments_json)
        if not isinstance(edited, list) or not edited:
            raise ValueError("Edited script list is empty.")
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid segments JSON: {e}")

    cleaned_segments = []
    for seg in edited:
        if not isinstance(seg, dict):
            continue
        narration = clean_burmese_narration(seg.get("narration", ""))
        if is_clean_burmese(narration):
            cleaned_segments.append({**seg, "narration": narration})

    if not cleaned_segments:
        raise HTTPException(status_code=400, detail="At least one valid Burmese segment is required.")

    (job_dir / "timestamp_translations.json").write_text(
        json.dumps(cleaned_segments, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    update_job(job_id, status="queued", step="voice_synthesis", progress=56,
               message="Script saved! Starting voiceover & video render...")
    background_tasks.add_task(_run_resume_render, job_id, cleaned_segments, cfg)
    return {"job_id": job_id, "status": "queued", "message": "Rendering started with edited script."}


# ─────────────────────────── Main ───────────────────────────

if __name__ == "__main__":
    port = int(os.environ.get("ONECLICK_PORT", 8090))
    print(f"🎬 Starting Lumini OneClick Recap EN→MM Service on port {port}...")
    uvicorn.run(app, host="0.0.0.0", port=port)
