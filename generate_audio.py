"""
Batch-generate natural Chinese neural voice MP3 clips for 晚安洗牌 using edge-tts.

Reads DEFAULT_WORDS, DEFAULT_SCENES, PINYIN_BANK, and SEED_WORDS directly from
index.html and preserves existing filename mappings in audio/manifest.json so
already-generated MP3 files are reused without re-synthesizing.

Usage:
  py -3.10 generate_audio.py
  py -3.10 generate_audio.py --voice zh-CN-XiaoyiNeural --rate=-20% --pitch=-4Hz
"""

import argparse
import asyncio
import json
import os
import re
import sys

try:
    import edge_tts
except ImportError:
    print("Please install edge-tts first: pip install edge-tts", file=sys.stderr)
    sys.exit(1)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HTML_PATH = os.path.join(BASE_DIR, "index.html")
AUDIO_DIR = os.path.join(BASE_DIR, "audio")
MANIFEST_PATH = os.path.join(AUDIO_DIR, "manifest.json")


def extract_items(html: str):
    def get_arr(name):
        m = re.search(rf"{name}\s*=\s*\[(.*?)\];", html, re.S)
        if not m:
            raise ValueError(f"Array {name} not found in index.html")
        return re.findall(r"'([^']+)'", m.group(1))

    words = get_arr("DEFAULT_WORDS")
    scenes = get_arr("DEFAULT_SCENES")

    m_pinyin = re.search(r"PINYIN_BANK\s*=\s*\{(.*?)\};", html, re.S)
    pinyin_words = re.findall(r"'([^']+)'", m_pinyin.group(1)) if m_pinyin else []

    m_seeds = re.search(r"SEED_WORDS\s*=\s*\[(.*?)\];", html, re.S)
    seed_words = re.findall(r"word:\s*'([^']+)'", m_seeds.group(1)) if m_seeds else []

    seen = set()
    entries = []

    def add(text, spoken=None):
        if text not in seen:
            seen.add(text)
            entries.append((text, spoken if spoken is not None else text))

    for w in words:
        add(w)
    for s in scenes:
        add(s)
    for pw in pinyin_words:
        add(pw)
    for sw in seed_words:
        add(f"引导词，{sw}", f"引导词，{sw}")

    add("放轻松，轻轻呼吸，想象一只晒暖的折纸小船。")
    return entries


def load_existing_manifest(voice, rate, pitch):
    if not os.path.exists(MANIFEST_PATH):
        return {}
    try:
        with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if (
            data.get("voice") == voice
            and data.get("rate") == rate
            and data.get("pitch") == pitch
            and isinstance(data.get("items"), dict)
        ):
            return data["items"]
    except Exception:
        pass
    return {}


async def synth_one(sem, idx, total, key, spoken, filename, voice, rate, pitch):
    out_path = os.path.join(AUDIO_DIR, filename)
    if os.path.exists(out_path) and os.path.getsize(out_path) > 800:
        return key, filename, True, "cached"

    async with sem:
        last_err = None
        for attempt in range(4):
            try:
                communicate = edge_tts.Communicate(
                    text=spoken,
                    voice=voice,
                    rate=rate,
                    pitch=pitch,
                )
                tmp_path = out_path + ".tmp"
                await communicate.save(tmp_path)
                if os.path.getsize(tmp_path) < 500:
                    raise RuntimeError("Generated audio file too small")
                os.replace(tmp_path, out_path)
                if idx % 25 == 0 or idx == total:
                    print(f"[{idx}/{total}] generated {filename} ({spoken})", flush=True)
                return key, filename, True, "ok"
            except Exception as e:
                last_err = e
                await asyncio.sleep(1.2 * (attempt + 1))
        print(f"[{idx}/{total}] FAILED {filename} ({spoken}): {last_err}", file=sys.stderr, flush=True)
        return key, filename, False, str(last_err)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--voice", default="zh-CN-XiaoxiaoNeural")
    parser.add_argument("--rate", default="-18%")
    parser.add_argument("--pitch", default="-4Hz")
    parser.add_argument("--concurrency", type=int, default=8)
    args = parser.parse_args()

    os.makedirs(AUDIO_DIR, exist_ok=True)
    with open(HTML_PATH, "r", encoding="utf-8") as f:
        html = f.read()

    entries = extract_items(html)
    existing = load_existing_manifest(args.voice, args.rate, args.pitch)

    # Preserve existing filenames and find max numeric index
    max_id = 0
    for fn in existing.values():
        m = re.match(r"c(\d+)\.mp3$", fn)
        if m:
            max_id = max(max_id, int(m.group(1)))

    plan = []
    cached_count = 0
    new_count = 0
    for key, spoken in entries:
        fn = existing.get(key)
        if fn and os.path.exists(os.path.join(AUDIO_DIR, fn)) and os.path.getsize(os.path.join(AUDIO_DIR, fn)) > 800:
            plan.append((key, spoken, fn))
            cached_count += 1
        else:
            if not fn:
                max_id += 1
                fn = f"c{max_id:04d}.mp3"
            plan.append((key, spoken, fn))
            new_count += 1

    print(f"Total unique={len(plan)}, cached={cached_count}, to_generate={new_count}", flush=True)

    sem = asyncio.Semaphore(args.concurrency)
    tasks = []
    to_gen_idx = 0
    for key, spoken, fn in plan:
        out_path = os.path.join(AUDIO_DIR, fn)
        if os.path.exists(out_path) and os.path.getsize(out_path) > 800:
            tasks.append(asyncio.sleep(0, result=(key, fn, True, "cached")))
        else:
            to_gen_idx += 1
            tasks.append(synth_one(sem, to_gen_idx, new_count, key, spoken, fn, args.voice, args.rate, args.pitch))

    results = await asyncio.gather(*tasks)
    items = {}
    ok_count = 0
    fail_count = 0
    for key, filename, ok, status in results:
        if ok:
            items[key] = filename
            ok_count += 1
        else:
            fail_count += 1

    manifest = {
        "voice": args.voice,
        "rate": args.rate,
        "pitch": args.pitch,
        "count": len(items),
        "items": items,
    }
    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, separators=(",", ":"))

    total_bytes = sum(
        os.path.getsize(os.path.join(AUDIO_DIR, fn))
        for fn in items.values()
        if os.path.exists(os.path.join(AUDIO_DIR, fn))
    )
    print(f"Done: ok={ok_count}, failed={fail_count}, total_size={total_bytes / (1024 * 1024):.2f} MB", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
