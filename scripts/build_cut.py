#!/usr/bin/env python3
"""按切点生成本文滤镜并执行剪切，音画同步、自动继承 HDR 标记。

cuts.json 示例（帧号）：
{
  "input": "E:/video/in.mp4",
  "fps": 30,
  "unit": "frames",
  "segments": [[0, 226], [235, 583], [591, 632]],
  "audio_source": "mix.wav",
  "audio_segments": [[0, 7.533], [7.833, 19.433], [19.7, 21.067]],
  "audio_gain_db": -2
}

省略 audio_source 与 audio_segments 时，音频跟随视频同一套切点（内录声同剪）。
unit 可为 frames 或 seconds。

用法:
  python build_cut.py cuts.json --out out.mp4
  python build_cut.py cuts.json --out out.mp4 --ass subs.ass
  python build_cut.py cuts.json --dry-run
"""
import argparse
import json
import os
import sys

from _common import ffmpeg, fmt_time, probe_json, run, setup_io

HDR_TAGS = {
    "arib-std-b67": "arib-std-b67",
    "smpte2084": "smpte2084",
    "bt709": "bt709",
}


def esc_filter_path(p):
    """filter 参数里的 Windows 路径需要转义盘符冒号。"""
    p = os.path.abspath(p).replace("\\", "/")
    return p.replace(":", "\\:")


def load_config(path):
    with open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    for key in ("input", "segments"):
        if key not in cfg:
            sys.exit(f"[错误] cuts.json 缺少字段 {key}")
    return cfg


def to_seconds(seg, unit, fps):
    if unit == "frames":
        return [s / fps for s in seg]
    return list(seg)


def validate(cfg):
    segs = cfg["segments"]
    fps = cfg.get("fps", 30)
    unit = cfg.get("unit", "frames")
    prev_end = -1e9
    problems = []
    for i, s in enumerate(segs):
        if len(s) != 2:
            problems.append(f"段 {i} 不是 [start, end]")
            continue
        if s[1] <= s[0]:
            problems.append(f"段 {i} 结束早于开始: {s}")
        sec = to_seconds(s, unit, fps)
        if unit == "seconds" and sec[1] - sec[0] < 0.15:
            problems.append(f"段 {i} 只保留 {sec[1] - sec[0]:.3f}s，"
                            f"低于 0.15s 建议并段（否则会听见咔哒声）")
        if sec[0] < prev_end - 1e-6:
            problems.append(f"段 {i} 与前一段重叠")
        prev_end = sec[1]
    if problems:
        print("[切点校验] 发现问题：")
        for p in problems:
            print("  - " + p)
        sys.exit(2)


def build_filter(cfg, fps, use_copy):
    segs = [to_seconds(s, cfg.get("unit", "frames"), fps) for s in cfg["segments"]]
    n = len(segs)
    parts = []
    labels_v, labels_a = [], []

    if use_copy:
        return None, segs, n

    for i, (a, b) in enumerate(segs):
        parts.append(f"[0:v]trim=start={a:.6f}:end={b:.6f},"
                     f"setpts=PTS-STARTPTS[v{i}]")
        labels_v.append(f"[v{i}]")
    parts.append("".join(labels_v) + f"concat=n={n}:v=1:a=0[vcat]")

    if cfg.get("audio_source"):
        asec = cfg.get("audio_segments")
        if not asec:
            sys.exit("[错误] 指定了 audio_source 但没有 audio_segments")
        if len(asec) != n:
            sys.exit(f"[错误] audio_segments {len(asec)} 段与 video {n} 段不一致")
        for i, (a, b) in enumerate(asec):
            parts.append(f"[1:a]atrim=start={a:.6f}:end={b:.6f},"
                         f"asetpts=PTS-STARTPTS[a{i}]")
    else:
        for i, (a, b) in enumerate(segs):
            parts.append(f"[0:a]atrim=start={a:.6f}:end={b:.6f},"
                         f"asetpts=PTS-STARTPTS[a{i}]")
    labels_a = [f"[a{i}]" for i in range(n)]
    gain = cfg.get("audio_gain_db", -2.0)
    parts.append("".join(labels_a) +
                 f"concat=n={n}:v=0:a=1,volume={gain}dB[acat]")

    return ";".join(parts), segs, n


def main():
    setup_io()
    ap = argparse.ArgumentParser()
    ap.add_argument("config")
    ap.add_argument("--out", default=None)
    ap.add_argument("--encoder", default="nvenc",
                    choices=["nvenc", "x265", "copy"])
    ap.add_argument("--ass", default=None, help="烧入 ASS 字幕（强制重编码）")
    ap.add_argument("--preview-sdr", action="store_true",
                    help="导出 SDR 预览（HLG→BT709 tonemap）")
    ap.add_argument("--dry-run", action="store_true",
                    help="只打印滤镜与时长，不执行")
    args = ap.parse_args()

    cfg = load_config(args.config)
    info = probe_json(cfg["input"])
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    fps = cfg.get("fps")
    if not fps:
        num, den = (v.get("r_frame_rate", "30/1").split("/") + ["1"])[:2]
        fps = float(num) / float(den or 1)
    trc = v.get("color_transfer", "unknown")
    pix = v.get("pix_fmt", "")
    is_hdr = trc in ("arib-std-b67", "smpte2084")
    validate(cfg)

    single = len(cfg["segments"]) == 1
    use_copy = (args.encoder == "copy" or (single and not args.ass))
    filt, segs, n = build_filter(cfg, fps, use_copy)

    total = sum(b - a for a, b in segs)
    removed = float(info["format"]["duration"]) - total
    print(f"源       {cfg['input']}  {float(info['format']['duration']):.3f}s  "
          f"{fps}fps  {'HDR/' + trc if is_hdr else 'SDR'}")
    print(f"保留     {n} 段，共 {total:.3f}s ({fmt_time(total)})，"
          f"剪掉 {removed:.3f}s")
    for i, (a, b) in enumerate(segs):
        print(f"  seg{i}  {a:>9.3f} → {b:>9.3f}   ({b - a:.3f}s)")
    if filt:
        print("\n滤镜：\n" + filt.replace(";", ";\n"))

    if args.dry_run:
        return

    out = args.out or os.path.splitext(cfg["input"])[0] + "_cut.mp4"
    cmd = [ffmpeg(), "-hide_banner", "-y", "-i", cfg["input"]]
    if cfg.get("audio_source"):
        cmd += ["-i", cfg["audio_source"]]

    if use_copy:
        cmd += ["-ss", f"{segs[0][0]:.6f}", "-to", f"{segs[0][1]:.6f}",
                "-c:v", "copy"]
        if cfg.get("audio_source"):
            cmd += ["-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "320k"]
        else:
            cmd += ["-c:a", "copy"]
        cmd += ["-movflags", "+faststart", out]
    else:
        vf = filt
        if args.ass:
            vf += f";[vcat]ass='{esc_filter_path(args.ass)}'[vout]"
            vmap = "[vout]"
        else:
            vmap = "[vcat]"
        if args.preview_sdr:
            vf += (f";{vmap}zscale=t=linear:npl=100,format=gbrpf32le,"
                   f"zscale=p=bt709,tonemap=hable:desat=0,"
                   f"zscale=t=bt709:m=bt709:r=tv,format=yuv420p[vout2]")
            vmap = "[vout2]"
        cmd += ["-filter_complex", vf, "-map", vmap, "-map", "[acat]"]

        if args.encoder == "nvenc":
            if args.preview_sdr:
                cmd += ["-c:v", "h264_nvenc", "-preset", "p7", "-cq", "19",
                        "-pix_fmt", "yuv420p"]
            else:
                cmd += ["-c:v", "hevc_nvenc", "-preset", "p7", "-tune", "hq",
                        "-cq", "17", "-pix_fmt", "p010le",
                        "-profile:v", "main10" if (is_hdr or "10" in pix) else "main"]
        elif args.encoder == "x265":
            cmd += ["-c:v", "libx265", "-crf", "18", "-preset", "slow",
                    "-pix_fmt", "yuv420p10le" if is_hdr else "yuv420p"]
        if is_hdr and not args.preview_sdr:
            cmd += ["-color_primaries", "bt2020",
                    "-color_trc", HDR_TAGS.get(trc, "arib-std-b67"),
                    "-colorspace", "bt2020nc", "-color_range", "tv"]
        cmd += ["-c:a", "aac", "-b:a", "320k", "-ar", "48000",
                "-shortest", "-movflags", "+faststart", out]

    run(cmd, quiet=False)
    print(f"\n完成 {out}  {os.path.getsize(out) / 1e6:.1f} MB  "
          f"{total:.3f}s")


if __name__ == "__main__":
    main()
