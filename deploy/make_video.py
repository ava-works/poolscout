#!/usr/bin/env python3
"""Builds the ≤3-minute demo video from the live dashboard + run log.

Scenes are screenshots of the real dashboard (headless Chrome) and a
terminal-style render of the real run history, each with a burned-in
caption, joined with slow zooms via ffmpeg. Re-run any time; the numbers
in the captions are read from data/runs.jsonl at build time.
"""

import json
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "demo"
OUT.mkdir(exist_ok=True)
W, H = 1920, 1080
CHROME = Path.home() / ".cache/puppeteer/chrome/linux-158.0.8127.91/chrome-linux64/chrome"
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_R = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
MONO = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"


def font(path, size):
    return ImageFont.truetype(path, size)


def screenshot(url, path, width=1400, height=7600):
    subprocess.run([str(CHROME), "--headless", "--no-sandbox", "--disable-gpu",
                    "--hide-scrollbars", f"--window-size={width},{height}",
                    f"--screenshot={path}", url],
                   check=True, capture_output=True, timeout=120)


def caption_bar(img, text):
    bar_h = 170
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, H - bar_h, W, H], fill=(18, 20, 24))
    f = font(FONT_R, 40)
    # wrap to two lines max
    words, lines, cur = text.split(), [], ""
    for word in words:
        if draw.textlength(cur + " " + word, font=f) > W - 160:
            lines.append(cur); cur = word
        else:
            cur = (cur + " " + word).strip()
    lines.append(cur)
    y = H - bar_h + (bar_h - 46 * len(lines)) // 2
    for line in lines[:2]:
        draw.text(((W - draw.textlength(line, font=f)) / 2, y), line,
                  font=f, fill=(245, 245, 240))
        y += 46
    return img


def scene_from_crop(full, top, caption, name):
    crop = full.crop((0, top, full.width, top + int(full.width * 9 / 16)))
    img = crop.resize((W, H))
    caption_bar(img, caption)
    path = OUT / f"{name}.png"
    img.save(path)
    return path


def title_card(runs, judged, passed):
    img = Image.new("RGB", (W, H), (251, 251, 249))
    d = ImageDraw.Draw(img)
    d.text((140, 300), "PoolScout", font=font(FONT, 130), fill=(22, 24, 29))
    d.rectangle([140, 470, 900, 478], fill=(22, 24, 29))
    d.text((140, 520), "An autonomous new-pool scout for Solana",
           font=font(FONT_R, 52), fill=(60, 64, 72))
    d.text((140, 620),
           f"{runs} unattended scan runs · {judged} pools judged · {passed} passed all 13 rules",
           font=font(MONO, 40), fill=(12, 107, 63))
    d.text((140, 700), "Every rejection logged. Every number cited. Data by CoinGecko.",
           font=font(FONT_R, 40), fill=(92, 98, 112))
    path = OUT / "scene-title.png"
    img.save(path)
    return path


def terminal_card():
    runs = [json.loads(l) for l in (ROOT / "data/runs.jsonl").read_text().splitlines() if l.strip()]
    git = subprocess.run(["git", "-C", str(ROOT), "log", "--format=%h %ad %s",
                          "--date=format:%m-%d %H:%M", "-14"],
                         capture_output=True, text=True).stdout.strip().splitlines()
    img = Image.new("RGB", (W, H), (18, 20, 24))
    d = ImageDraw.Draw(img)
    y = 70
    d.text((90, y), "$ poolscout status — real run history", font=font(MONO, 38),
           fill=(140, 220, 170)); y += 80
    for r in runs[-8:]:
        d.text((90, y),
               f"{r['run_id']}  scanned {r['scanned']:>4}  rejected {r['rejected']:>4}  "
               f"passed {r['passed']}  api_calls {r['api_calls']}",
               font=font(MONO, 34), fill=(230, 230, 225)); y += 52
    y += 30
    d.text((90, y), "$ git log — each scan commits its own decision log",
           font=font(MONO, 38), fill=(140, 220, 170)); y += 80
    for line in git[:7]:
        d.text((90, y), line[:88], font=font(MONO, 32), fill=(200, 200, 195)); y += 48
    caption_bar(img, "It runs on a 30-minute timer and publishes its own log. Nobody is at the keyboard.")
    path = OUT / "scene-terminal.png"
    img.save(path)
    return path


def main():
    runs = [json.loads(l) for l in (ROOT / "data/runs.jsonl").read_text().splitlines() if l.strip()]
    judged = sum(r["scanned"] for r in runs)
    passed = sum(r["passed"] for r in runs)

    full_path = OUT / "dashboard-full.png"
    screenshot(f"file://{ROOT}/docs/index.html", full_path)
    full = Image.open(full_path)

    # Crop offsets measured on the live dashboard 2026-12-15 (129 runs,
    # 3 briefings shown). The page grows with briefing cards, so re-measure
    # these if scenes drift from their captions.
    scenes = [
        (title_card(len(runs), judged, passed), 7),
        (scene_from_crop(full, 0,
                         "Roughly 20 new Solana pools appear every minute. Most are dust. "
                         "PoolScout reads the firehose so a human doesn't have to.", "scene-dash"), 18),
        (scene_from_crop(full, 440,
                         "Survivors get a briefing where every number names the CoinGecko "
                         "endpoint it came from. Nothing is estimated.", "scene-brief"), 26),
        (scene_from_crop(full, 3980,
                         "Every rejection is logged with the exact rule and value that fired — "
                         "thin liquidity, live mint authority, sell pressure.", "scene-reject"), 26),
        (scene_from_crop(full, 6180,
                         "Thirteen hard rules, applied the same way every run. "
                         "No model, no discretion, no trades.", "scene-rules"), 20),
        (terminal_card(), 24),
        (scene_from_crop(full, 0,
                         "PoolScout — ava-works.github.io/poolscout · "
                         "github.com/ava-works/poolscout · Data by CoinGecko.", "scene-close"), 10),
    ]

    clips = []
    for i, (img, seconds) in enumerate(scenes):
        clip = OUT / f"clip{i}.mp4"
        frames = seconds * 30
        subprocess.run([
            "ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-i", str(img),
            "-vf", (f"scale=2400:1350,zoompan=z='min(1+0.0006*on,1.08)':d={frames}"
                    f":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={W}x{H}:fps=30"),
            "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip),
        ], check=True)
        clips.append(clip)

    listing = OUT / "clips.txt"
    listing.write_text("".join(f"file '{c.name}'\n" for c in clips))
    final = OUT / "poolscout-demo.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat",
                    "-safe", "0", "-i", str(listing), "-c", "copy", str(final)],
                   check=True)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                            "format=duration,size", "-of", "json", str(final)],
                           capture_output=True, text=True)
    print(final, probe.stdout)


if __name__ == "__main__":
    main()
