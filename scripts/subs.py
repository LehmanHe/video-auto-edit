#!/usr/bin/env python3
"""ASS 字幕生成与烧录。

build: SRT → ASS（含片头卡、样式、逐字弹跳）
burn : 把 ASS 烧进视频，自动继承 HDR 标记

用法:
  python subs.py build --srt subs.srt --style cartoon --title "暖暖" \
      --subtitle "弹唱：Zoe" --date "2026年12月13日" --out subs.ass
  python subs.py burn --video cut.mp4 --ass subs.ass --out final.mp4
"""
import argparse
import os
import random
import re
import sys
import zlib

from _common import ffmpeg, probe_json, run, setup_io

PLAY_W, PLAY_H = 1920, 1080


def ass_color(hex_rgb, alpha=0):
    """#RRGGBB → &HAABBGGRR（ASS 是 BGR 序，alpha 00 为不透明）。"""
    h = hex_rgb.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return f"&H{alpha:02X}{b:02X}{g:02X}{r:02X}"


STYLES = {
    "elegant": dict(font="思源宋体 CN", size=54, primary="#FFFFFF",
                    outline="#1A1A1A", back="#000000", bold=0,
                    outline_w=2.0, shadow=1.0, margin_v=96),
    "cartoon": dict(font="ZCOOL KuaiLe", size=92, primary="#FFD24A",
                    outline="#FFFFFF", back="#4A2C0A", bold=0,
                    outline_w=5.0, shadow=7.0, margin_v=120),
    "plain": dict(font="Microsoft YaHei", size=52, primary="#FFFFFF",
                  outline="#000000", back="#000000", bold=0,
                  outline_w=2.5, shadow=1.0, margin_v=80),
}


def style_line(name, s, align=2, scale=100):
    return (f"Style: {name},{s['font']},{s['size']},"
            f"{ass_color(s['primary'])},{ass_color(s['primary'])},"
            f"{ass_color(s['outline'])},{ass_color(s['back'])},"
            f"{s['bold']},0,0,0,{scale},{scale},0,0,1,"
            f"{s['outline_w']},{s['shadow']},{align},60,60,{s['margin_v']},1")


def ass_ts(sec):
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return f"{h:d}:{m:02d}:{s:05.2f}"


def esc_text(t):
    return t.replace("\\", "＼").replace("{", "（").replace("}", "）")


def parse_srt(path):
    with open(path, "r", encoding="utf-8-sig") as f:
        raw = f.read().replace("\r\n", "\n")
    out = []
    for block in re.split(r"\n\s*\n", raw.strip()):
        lines = [x for x in block.split("\n") if x.strip()]
        if len(lines) < 2:
            continue
        idx = 0
        if "-->" not in lines[0]:
            idx = 1
        m = re.match(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*"
                     r"(\d+):(\d+):(\d+)[,.](\d+)", lines[idx])
        if not m:
            continue
        g = [int(x) for x in m.groups()]
        st = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000
        en = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000
        text = " ".join(lines[idx + 1:]).strip()
        if text:
            out.append([st, en, text])
    return out


def split_long(items, max_chars):
    res = []
    for st, en, text in items:
        if len(text) <= max_chars:
            res.append([st, en, text])
            continue
        n = -(-len(text) // max_chars)
        chunk = -(-len(text) // n)
        parts = [text[i:i + chunk] for i in range(0, len(text), chunk)]
        total = sum(len(p) for p in parts)
        t = st
        for p in parts:
            d = (en - st) * len(p) / total
            res.append([t, min(en, t + d), p])
            t += d
    return res


def char_events(st, en, text, style, y):
    """逐字弹跳：每个字一个事件，用 \\an5+\\pos 定位在自己那一格。

    位宽按全角 1.0em / 半角 0.55em 估算，整体居中后依次错开起始时间。
    """
    s = STYLES[style]
    size = s["size"]
    widths = [size * (1.0 if ord(c) > 0x2E80 else 0.55) for c in text]
    total = sum(widths)
    x = PLAY_W / 2 - total / 2
    rnd = random.Random(zlib.crc32(text.encode("utf-8")))
    step = 0.058
    lines = []
    for i, ch in enumerate(text):
        w = widths[i]
        cx = x + w / 2
        delay = i * step * 1000
        rot = rnd.uniform(-3.6, 3.6)
        t0 = st + i * step
        if t0 > en - 0.1:
            break
        head = (f"{{\\an5\\pos({cx:.0f},{y})\\frz{rot:.1f}"
                f"\\fscx55\\fscy55\\t({delay:.0f},{delay + 130:.0f},"
                f"\\fscx120\\fscy120)\\t({delay + 130:.0f},{delay + 260:.0f},"
                f"\\fscx100\\fscy100)}}")
        lines.append(f"Dialogue: 0,{ass_ts(t0)},{ass_ts(en)},Cartoon,,0,0,0,,"
                     f"{head}{esc_text(ch)}")
        x += w
    return lines


def build(args):
    items = split_long(parse_srt(args.srt), args.max_chars)
    style = args.style if args.style in STYLES else "cartoon"
    s = STYLES[style]
    y = PLAY_H - s["margin_v"] - s["size"] * 0.6

    header = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {PLAY_W}",
        f"PlayResY: {PLAY_H}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.2020",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
        "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        style_line("Lyric", s),
        style_line("Cartoon", s),
        style_line("Title", dict(s, size=args.title_size,
                                 primary=args.title_color,
                                 outline_w=6.0, shadow=8.0), align=5),
        style_line("Sub", dict(s, size=int(s["size"] * 0.52)), align=5),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, "
        "MarginV, Effect, Text",
    ]

    events = []
    if args.title:
        t_start = args.title_start
        t_end = t_start + args.title_dur
        cy = PLAY_H * 0.42
        events.append(
            f"Dialogue: 1,{ass_ts(t_start)},{ass_ts(t_end)},Title,,0,0,0,,"
            f"{{\\fad(600,800)\\pos({PLAY_W // 2},{cy:.0f})}}"
            f"{esc_text(args.title)}")
        if args.subtitle:
            events.append(
                f"Dialogue: 1,{ass_ts(t_start + 0.9)},{ass_ts(t_end)},Sub,,0,0,0,,"
                f"{{\\fad(500,700)\\pos({PLAY_W // 2},{cy + args.title_size * 0.95:.0f})}}"
                f"{esc_text(args.subtitle)}")
        if args.date:
            events.append(
                f"Dialogue: 1,{ass_ts(t_start + 1.4)},{ass_ts(t_end)},Sub,,0,0,0,,"
                f"{{\\fad(500,700)\\pos({PLAY_W // 2},{cy + args.title_size * 1.55:.0f})}}"
                f"{esc_text(args.date)}")

    for st, en, text in items:
        if args.bounce and style == "cartoon":
            events.extend(char_events(st, en, text, style, y))
        else:
            events.append(f"Dialogue: 0,{ass_ts(st)},{ass_ts(en)},Lyric,,0,0,0,,"
                          f"{{\\fad(200,200)}}{esc_text(text)}")

    with open(args.out, "w", encoding="utf-8") as f:
        f.write("\n".join(header + events) + "\n")

    print(f"生成 {args.out}  样式 {style}  字幕 {len(items)} 句  "
          f"事件 {len(events)} 条")
    if style == "cartoon" and not args.bounce:
        print("  提示：卡通样式通常配合 --bounce 逐字弹跳效果更好")


def burn(args):
    info = probe_json(args.video)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    trc = v.get("color_transfer", "bt709")
    is_hdr = trc in ("arib-std-b67", "smpte2084")
    p = os.path.abspath(args.ass).replace("\\", "/").replace(":", "\\:")

    vf = f"ass='{p}'"
    cmd = [ffmpeg(), "-hide_banner", "-y", "-i", args.video,
           "-vf", vf]
    if args.preview_sdr:
        cmd = [ffmpeg(), "-hide_banner", "-y", "-i", args.video,
               "-filter_complex",
               f"[0:v]{vf},zscale=t=linear:npl=100,format=gbrpf32le,"
               f"zscale=p=bt709,tonemap=hable:desat=0,"
               f"zscale=t=bt709:m=bt709:r=tv,format=yuv420p[v]",
               "-map", "[v]", "-map", "0:a?",
               "-c:v", "h264_nvenc", "-preset", "p7",
               "-cq", "19", "-pix_fmt", "yuv420p"]
    else:
        cmd += ["-c:v", "hevc_nvenc", "-preset", "p7", "-tune", "hq",
                "-cq", "17", "-pix_fmt", "p010le", "-profile:v",
                "main10" if is_hdr else "main"]
        if is_hdr:
            cmd += ["-color_primaries", "bt2020", "-color_trc", trc,
                    "-colorspace", "bt2020nc", "-color_range", "tv"]

    if args.audio_copy:
        cmd += ["-c:a", "copy"]
    else:
        cmd += ["-c:a", "aac", "-b:a", "320k", "-ar", "48000"]

    cmd += ["-movflags", "+faststart", args.out]
    run(cmd, quiet=False)
    print(f"完成 {args.out}  {os.path.getsize(args.out) / 1e6:.1f} MB")


def main():
    setup_io()
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="SRT → ASS")
    b.add_argument("--srt", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--style", default="cartoon",
                   choices=list(STYLES.keys()))
    b.add_argument("--title", default=None)
    b.add_argument("--subtitle", default=None)
    b.add_argument("--date", default=None)
    b.add_argument("--title-size", type=int, default=170)
    b.add_argument("--title-color", default="#FFF3D6")
    b.add_argument("--title-start", type=float, default=0.6)
    b.add_argument("--title-dur", type=float, default=5.4)
    b.add_argument("--bounce", action="store_true", help="逐字弹跳动画")
    b.add_argument("--max-chars", type=int, default=18)

    u = sub.add_parser("burn", help="烧录 ASS 到视频")
    u.add_argument("--video", required=True)
    u.add_argument("--ass", required=True)
    u.add_argument("--out", required=True)
    u.add_argument("--preview-sdr", action="store_true")
    u.add_argument("--audio-copy", action="store_true")

    args = ap.parse_args()
    build(args) if args.cmd == "build" else burn(args)


if __name__ == "__main__":
    main()
