#!/usr/bin/env python3
"""
Arabic vertical Reel (9:16) generator using edge-tts, Pillow (raqm RTL), and ffmpeg.
Reads scenes from data/script.json (or optional CLI overrides) and outputs output.mp4.
"""
import asyncio
import json
import math
import os
import random
import struct
import subprocess
import sys
import wave

import edge_tts
from PIL import Image, ImageDraw, ImageFont

W, H, FPS = 720, 1280, 25
XFADE = 0.5
SR = 44100

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]
FONT_PATH = next((p for p in FONT_CANDIDATES if os.path.exists(p)), FONT_CANDIDATES[-1])

font_badge = ImageFont.truetype(FONT_PATH, 24, layout_engine=ImageFont.Layout.RAQM)
font_title = ImageFont.truetype(FONT_PATH, 46, layout_engine=ImageFont.Layout.RAQM)
font_sub = ImageFont.truetype(FONT_PATH, 38, layout_engine=ImageFont.Layout.RAQM)
font_cta = ImageFont.truetype(FONT_PATH, 26, layout_engine=ImageFont.Layout.RAQM)


def hex_to_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def get_duration(path):
    out = subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", path
    ]).decode().strip()
    return float(out)


def make_background(top_hex, bot_hex, seed):
    t_rgb = hex_to_rgb(top_hex)
    b_rgb = hex_to_rgb(bot_hex)
    img = Image.new("RGB", (W, H), b_rgb)
    draw = ImageDraw.Draw(img)
    for y in range(H):
        f = y / (H - 1)
        c = tuple(int(t_rgb[i] * (1 - f) + b_rgb[i] * f) for i in range(3))
        draw.line([(0, y), (W, y)], fill=c)
    # Subtle geometric engineering grid overlay
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(ov)
    for x in range(0, W, 60):
        od.line([(x, 0), (x, H)], fill=(245, 197, 99, 14), width=1)
    for y in range(0, H, 60):
        od.line([(0, y), (W, y)], fill=(245, 197, 99, 14), width=1)
    rng = random.Random(seed)
    for _ in range(5):
        cx, cy = rng.randint(80, W - 80), rng.randint(180, H - 280)
        r = rng.randint(90, 240)
        od.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(245, 197, 99, 26), width=2)
    return Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB")


def measure_ar(draw, text, font):
    b = draw.textbbox((0, 0), text, font=font, direction="rtl", language="ar")
    return b[2] - b[0], b[3] - b[1]


def draw_pill_dot_rtl(draw, right_txt, left_txt, font, center_y, bg, border, text_c, dot_c):
    wr, hr = measure_ar(draw, right_txt, font)
    wl, hl = measure_ar(draw, left_txt, font)
    gap = 24
    total_w = wr + gap + wl
    if bg is not None:
        h_box = max(hr, hl) + 22
        y0 = center_y - h_box // 2
        draw.rounded_rectangle([(W - total_w) // 2 - 24, y0, (W + total_w) // 2 + 24, y0 + h_box],
                               radius=h_box // 2, fill=bg, outline=border, width=2)
    xr = (W + total_w) // 2 - wr
    xl = (W - total_w) // 2
    ty = center_y - max(hr, hl) // 2 - 4
    draw.text((xr, ty), right_txt, font=font, fill=text_c, direction="rtl", language="ar")
    draw.text((xl, ty), left_txt, font=font, fill=text_c, direction="rtl", language="ar")
    cx = xl + wl + gap // 2
    draw.ellipse([cx - 3, center_y - 3, cx + 3, center_y + 3], fill=dot_c)


def draw_colored_line_rtl(draw, line_text, y, highlight_words, accent_rgb, alpha=255):
    words = line_text.split()
    space_w, _ = measure_ar(draw, " ", font_sub)
    space_w = max(space_w, 12)
    items, total_w = [], 0
    for w in words:
        is_hi = w in highlight_words
        ww, _ = measure_ar(draw, w, font_sub)
        items.append((w, ww, is_hi))
        total_w += ww
    total_w += space_w * max(0, len(items) - 1)
    cur_x = (W + total_w) // 2
    for w, ww, is_hi in items:
        cur_x -= ww
        color = (*accent_rgb, alpha) if is_hi else (255, 250, 240, alpha)
        draw.text((cur_x, y), w, font=font_sub, fill=color, direction="rtl", language="ar",
                  stroke_width=4, stroke_fill=(10, 8, 6, min(230, alpha)))
        cur_x -= space_w


async def synthesize_all(scenes, voice, rate, tmp_dir):
    for i, sc in enumerate(scenes):
        out_mp3 = os.path.join(tmp_dir, f"scene_{i}.mp3")
        comm = edge_tts.Communicate(sc["narration"], voice=voice, rate=rate)
        await comm.save(out_mp3)
        sc["audio"] = out_mp3


def build_ambient(total_dur, scene_starts, out_wav):
    total_samples = int(total_dur * SR)
    with wave.open(out_wav, "w") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        chunk = 4096
        for start in range(0, total_samples, chunk):
            end = min(start + chunk, total_samples)
            buf = bytearray()
            for n in range(start, end):
                tt = n / SR
                env = min(1.0, tt / 1.0) if tt < 1.0 else (max(0.0, (total_dur - tt) / 1.5) if tt > total_dur - 1.5 else 1.0)
                lfo = 0.8 + 0.2 * math.sin(2 * math.pi * 0.14 * tt)
                pad = (
                    0.35 * math.sin(2 * math.pi * 73.42 * tt) +
                    0.24 * math.sin(2 * math.pi * 110.0 * tt) +
                    0.18 * math.sin(2 * math.pi * 146.83 * tt)
                ) * lfo * env * 0.11
                chime = 0.0
                for idx, st in enumerate(scene_starts):
                    dt = tt - st
                    if 0.0 <= dt < 2.0:
                        ce = math.exp(-dt * 2.5) * (1.0 - math.exp(-dt * 40.0))
                        freq = 293.66 if idx % 2 == 0 else 440.0
                        chime += ce * math.sin(2 * math.pi * freq * dt) * 0.07
                v = int(max(-0.98, min(0.98, pad + chime)) * 32767)
                buf += struct.pack("<hh", v, v)
            wf.writeframes(buf)


def main():
    with open("data/script.json", "r", encoding="utf-8") as f:
        cfg = json.load(f)

    # Optional overrides from GitHub Actions workflow_dispatch
    custom_title = os.environ.get("CUSTOM_TITLE", "").strip()
    custom_text = os.environ.get("CUSTOM_TEXT", "").strip()
    if custom_title and custom_text:
        cfg["title"] = custom_title
        parts = [p.strip() for p in custom_text.split("।") if p.strip()]
        if len(parts) == 1:
            parts = [p.strip() for p in custom_text.split("\n") if p.strip()]
        if len(parts) == 1:
            parts = [custom_text]
        cfg["scenes"] = [
            {
                "headline": custom_title,
                "narration": part,
                "caption_lines": [part[j:j + 34] for j in range(0, min(len(part), 68), 34)],
                "highlight_words": part.split()[:2],
                "bg_top": "#1c130a" if i % 2 == 0 else "#101b2c",
                "bg_bottom": "#080706",
            }
            for i, part in enumerate(parts)
        ]

    tmp_dir = "build_tmp"
    os.makedirs(tmp_dir, exist_ok=True)
    scenes = cfg["scenes"]
    accent_rgb = hex_to_rgb(cfg.get("accent_color", "#F5C563"))
    voice = cfg.get("voice", "ar-SA-HamedNeural")
    rate = cfg.get("voice_rate", "-3%")

    asyncio.run(synthesize_all(scenes, voice, rate, tmp_dir))

    t = 0.0
    for i, sc in enumerate(scenes):
        d = get_duration(sc["audio"])
        sc["audio_dur"] = d
        sc["dur"] = d + 0.35
        sc["start"] = t
        sc["end"] = t + sc["dur"]
        t = sc["end"]
        sc["bg"] = make_background(sc.get("bg_top", "#1a140c"), sc.get("bg_bottom", "#080706"), i + 10)
    total_dur = t

    # Mix voice tracks
    inputs, parts = [], []
    for i, sc in enumerate(scenes):
        inputs += ["-i", sc["audio"]]
        ms = int((sc["start"] + 0.1) * 1000)
        parts.append(f"[{i}:a]adelay={ms}|{ms},volume=1.35[a{i}]")
    labels = "".join(f"[a{i}]" for i in range(len(scenes)))
    voice_wav = os.path.join(tmp_dir, "voice.wav")
    subprocess.check_call([
        "ffmpeg", "-y", "-v", "error", *inputs,
        "-filter_complex", ";".join(parts) + f";{labels}amix=inputs={len(scenes)}:normalize=0,apad=whole_dur={total_dur:.3f}[out]",
        "-map", "[out]", "-ar", str(SR), "-ac", "2", voice_wav
    ])

    ambient_wav = os.path.join(tmp_dir, "ambient.wav")
    build_ambient(total_dur, [s["start"] for s in scenes], ambient_wav)
    final_audio = os.path.join(tmp_dir, "final.m4a")
    subprocess.check_call([
        "ffmpeg", "-y", "-v", "error", "-i", voice_wav, "-i", ambient_wav,
        "-filter_complex", "[0:a][1:a]amix=inputs=2:normalize=0,alimiter=limit=0.95[out]",
        "-map", "[out]", "-c:a", "aac", "-b:a", "160k", "-t", f"{total_dur:.3f}", final_audio
    ])

    rng = random.Random(7)
    particles = [(rng.uniform(0, W), rng.uniform(0, H), rng.uniform(1.5, 3.5), rng.uniform(-16, -6)) for _ in range(28)]

    out_mp4 = "output.mp4"
    total_frames = int(total_dur * FPS)
    proc = subprocess.Popen([
        "ffmpeg", "-y", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
        "-i", "-", "-i", final_audio,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
        "-c:a", "copy", "-movflags", "+faststart", "-shortest", out_mp4
    ], stdin=subprocess.PIPE)

    for fidx in range(total_frames):
        gt = fidx / FPS
        si = next((i for i, s in enumerate(scenes) if s["start"] <= gt < s["end"]), len(scenes) - 1)
        s = scenes[si]
        lt = gt - s["start"]
        base = s["bg"]
        if si > 0 and lt < XFADE:
            base = Image.blend(scenes[si - 1]["bg"], base, lt / XFADE)

        ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        od = ImageDraw.Draw(ov)
        p = max(0.0, min(1.0, lt / s["dur"]))

        for bx, by, rad, vy in particles:
            px = (bx + 6 * math.sin(gt * 0.7 + by * 0.02)) % W
            py = (by + vy * gt) % H
            od.ellipse([px - rad, py - rad, px + rad, py + rad], fill=(*accent_rgb, 110))

        # Top scene progress bars
        seg_w = (W - 56 - 8 * (len(scenes) - 1)) // len(scenes)
        for i in range(len(scenes)):
            sx = 28 + i * (seg_w + 8)
            od.rounded_rectangle([sx, 26, sx + seg_w, 32], radius=3, fill=(255, 255, 255, 70))
            if i < si:
                od.rounded_rectangle([sx, 26, sx + seg_w, 32], radius=3, fill=(*accent_rgb, 240))
            elif i == si:
                od.rounded_rectangle([sx, 26, sx + max(6, int(seg_w * p)), 32], radius=3, fill=(*accent_rgb, 250))

        draw_pill_dot_rtl(
            od, cfg.get("badge", "وثائقي"), f"{si + 1}/{len(scenes)}", font_badge, 80,
            bg=(18, 14, 10, 155), border=(*accent_rgb, 180), text_c=(*accent_rgb, 250), dot_c=(*accent_rgb, 240)
        )

        # Headline
        tw, _ = measure_ar(od, s["headline"], font_title)
        od.text(((W - tw) // 2, 160), s["headline"], font=font_title, fill=(255, 248, 232, 248),
                direction="rtl", language="ar", stroke_width=4, stroke_fill=(10, 8, 6, 220))
        od.rounded_rectangle([(W - 140) // 2, 244, (W + 140) // 2, 249], radius=3, fill=(*accent_rgb, 230))

        # Center animated circle accent
        pulse = 110 + int(18 * math.sin(gt * 2.2))
        od.ellipse([W // 2 - pulse, H // 2 - pulse - 30, W // 2 + pulse, H // 2 + pulse - 30],
                   outline=(*accent_rgb, 95), width=3)

        # Caption box
        cap_lines = s.get("caption_lines", [])
        line_h = 62
        box_h = max(1, len(cap_lines)) * line_h + 44
        cy0 = H - 300 if si == len(scenes) - 1 else H - 250
        od.rounded_rectangle([38, cy0, W - 38, cy0 + box_h], radius=22,
                             fill=(14, 10, 7, 150), outline=(*accent_rgb, 95), width=2)
        for li, line in enumerate(cap_lines):
            draw_colored_line_rtl(od, line, cy0 + 22 + li * line_h, s.get("highlight_words", []), accent_rgb)

        if si == len(scenes) - 1 and cfg.get("cta"):
            cw, ch = measure_ar(od, cfg["cta"], font_cta)
            od.rounded_rectangle([(W - cw) // 2 - 28, H - 132, (W + cw) // 2 + 28, H - 132 + ch + 22],
                                 radius=28, fill=(*accent_rgb, 245))
            od.text(((W - cw) // 2, H - 124), cfg["cta"], font=font_cta, fill=(22, 15, 7, 255),
                    direction="rtl", language="ar")

        draw_pill_dot_rtl(
            od, cfg.get("footer_right", "صانع ريلز"), cfg.get("footer_left", "عينة"), font_badge, H - 40,
            bg=None, border=None, text_c=(235, 222, 196, 165), dot_c=(*accent_rgb, 170)
        )

        # Bottom overall progress bar
        od.rectangle([0, H - 6, W, H], fill=(255, 255, 255, 45))
        od.rectangle([0, H - 6, int(W * min(1.0, gt / total_dur)), H], fill=(*accent_rgb, 255))

        frame = Image.alpha_composite(base.convert("RGBA"), ov).convert("RGB")
        proc.stdin.write(frame.tobytes())

    proc.stdin.close()
    if proc.wait() != 0:
        sys.exit("ffmpeg failed")
    print(f"Created {out_mp4} ({os.path.getsize(out_mp4) / (1024 * 1024):.2f} MB, {total_dur:.1f}s)")


if __name__ == "__main__":
    main()
