#!/usr/bin/env python3
"""成片质检：时长、真峰值、响度、HDR 标记、音画时长差、抽帧。

不通过时退出码为 1，便于在流程里直接中断。

用法:
  python qc.py final.mp4 --expect-duration 106.6 --reference 源.mp4
  python qc.py final.mp4 --expect-duration 106.6 --frames 4 --outdir qc
"""
import argparse
import os
import re
import subprocess
import sys

from _common import ffmpeg, fmt_time, probe_json, setup_io

PEAK_MIN, PEAK_MAX = -6.0, 0.0      # 真峰值允许区间 dBTP
DUR_TOL = 0.12                      # 时长容差（秒）
AV_TOL = 0.05                       # 音视频时长差容差


def measure_loudness(path):
    p = subprocess.run([ffmpeg(), "-hide_banner", "-nostats", "-i", path,
                        "-af", "ebur128=peak=true", "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    text = p.stderr
    out = {}
    summary = text[text.rfind("Summary:"):] if "Summary:" in text else text
    m = re.search(r"I:\s*(-?[\d.]+)\s*LUFS", summary)
    if m:
        out["lufs"] = float(m.group(1))
    m = re.search(r"Peak:\s*(-?[\d.]+)\s*dBFS", summary)
    if m:
        out["true_peak"] = float(m.group(1))
    m = re.search(r"LRA:\s*(-?[\d.]+)\s*LU", summary)
    if m:
        out["lra"] = float(m.group(1))
    return out


def extract_frames(path, n, outdir):
    os.makedirs(outdir, exist_ok=True)
    info = probe_json(path)
    dur = float(info["format"]["duration"])
    outs = []
    for i in range(n):
        t = dur * (i + 1) / (n + 1)
        out = os.path.join(outdir, f"qc_{i + 1}_{t:.1f}s.png")
        subprocess.run([ffmpeg(), "-hide_banner", "-v", "error", "-y",
                        "-ss", f"{t:.3f}", "-i", path, "-frames:v", "1",
                        "-vf", "scale=960:-1", out], capture_output=True)
        if os.path.isfile(out):
            outs.append(out)
    return outs


def main():
    setup_io()
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("--expect-duration", type=float, default=None)
    ap.add_argument("--reference", default=None, help="源文件，用来比对 HDR 标记")
    ap.add_argument("--frames", type=int, default=0, help="抽 N 帧供肉眼确认")
    ap.add_argument("--outdir", default="qc_frames")
    ap.add_argument("--skip-loudness", action="store_true")
    ap.add_argument("--allow-sdr", action="store_true",
                    help="接受输出为 SDR（预览版），跳过 HDR 标记比对")
    args = ap.parse_args()

    fails, warns = [], []
    info = probe_json(args.input)
    dur = float(info["format"]["duration"])
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    a = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)

    print(f"文件   {args.input}")
    print(f"时长   {dur:.3f}s ({fmt_time(dur)})   "
          f"{v['width']}x{v['height']} {v.get('codec_name')} "
          f"{v.get('pix_fmt')}")
    print(f"色彩   {v.get('color_primaries')}/{v.get('color_transfer')}/"
          f"{v.get('color_space')}")

    if args.expect_duration is not None:
        d = dur - args.expect_duration
        ok = abs(d) <= DUR_TOL
        print(f"时长差 {d:+.3f}s (容差 ±{DUR_TOL})  {'OK' if ok else 'FAIL'}")
        if not ok:
            fails.append(f"时长偏差 {d:+.3f}s")

    if a:
        adur = float(a.get("duration", 0) or 0)
        diff = abs(adur - dur)
        ok = diff <= AV_TOL
        print(f"音画   audio {adur:.3f}s  diff {diff * 1000:.0f}ms  "
              f"{'OK' if ok else 'FAIL'}")
        if not ok:
            fails.append(f"音视频时长差 {diff * 1000:.0f}ms，可能不同步")
    else:
        fails.append("没有音轨")

    if not args.skip_loudness:
        l = measure_loudness(args.input)
        tp = l.get("true_peak")
        print(f"响度   I {l.get('lufs', float('nan')):.1f} LUFS  "
              f"真峰值 {tp if tp is not None else 'n/a'} dBTP  "
              f"LRA {l.get('lra', float('nan')):.1f} LU")
        if tp is None:
            warns.append("未能测得真峰值")
        elif tp > PEAK_MAX:
            fails.append(f"真峰值 {tp:+.2f} dBTP 已过冲（会削波）")
        elif tp < PEAK_MIN:
            warns.append(f"真峰值 {tp:+.2f} dBTP 偏低，音量不够")

    if args.reference and not args.allow_sdr:
        rinfo = probe_json(args.reference)
        rv = next(s for s in rinfo["streams"] if s["codec_type"] == "video")
        same = (rv.get("color_transfer") == v.get("color_transfer")
                and rv.get("color_primaries") == v.get("color_primaries"))
        print(f"HDR标记 {'与源一致' if same else '与源不一致 → 会偏色'}")
        if not same:
            fails.append("HDR 标记与源不一致")

    if args.frames:
        outs = extract_frames(args.input, args.frames, args.outdir)
        print(f"抽帧   {len(outs)} 张 → {os.path.abspath(args.outdir)}")
        for o in outs:
            print("   " + os.path.basename(o))

    print("-" * 48)
    if fails:
        print("结论：FAIL")
        for f in fails:
            print("  ✗ " + f)
        for w in warns:
            print("  ! " + w)
        sys.exit(1)
    print("结论：PASS" + (f"（{len(warns)} 条提醒）" if warns else ""))
    for w in warns:
        print("  ! " + w)


if __name__ == "__main__":
    main()
