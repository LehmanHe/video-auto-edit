#!/usr/bin/env python3
"""素材体检：色彩/HDR、帧率、音轨、可直拷判定、峰值电平。

用法:
  python probe_media.py 输入.mp4
  python probe_media.py 输入.mp4 --peak --at 30.8 106.6
  python probe_media.py 输入.mp4 --json
"""
import argparse
import json
import re

from _common import (db, ffmpeg, ffprobe, fmt_time, probe_json, run,
                     setup_io)

HDR_MAP = {
    "arib-std-b67": "HLG",
    "smpte2084": "PQ / HDR10",
    "smpte428": "HDR",
    "bt709": "SDR",
}


def analyze(path):
    info = probe_json(path)
    fmt = info.get("format", {})
    v = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    a = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    res = {"file": path, "duration": float(fmt.get("duration", 0) or 0),
           "bitrate": int(fmt.get("bit_rate", 0) or 0)}

    if v:
        num, den = (v.get("r_frame_rate", "30/1").split("/") + ["1"])[:2]
        fps = float(num) / float(den or 1)
        trc = v.get("color_transfer", "unknown")
        pix = v.get("pix_fmt", "")
        depth = 10 if ("10" in pix or "12" in pix) else 8
        side = json.dumps(v.get("side_data_list", "")) + \
            json.dumps(fmt.get("tags", ""))
        res["video"] = {
            "codec": v.get("codec_name"), "width": v.get("width"),
            "height": v.get("height"), "fps": round(fps, 3),
            "pix_fmt": pix, "bit_depth": depth,
            "color_primaries": v.get("color_primaries"),
            "color_transfer": trc, "colorspace": v.get("color_space"),
            "color_range": v.get("color_range"),
            "hdr": HDR_MAP.get(trc, "未知/未标记"),
            "dolby_vision": ("DOVI" in side or "dovi" in side.lower()),
            "frames_total": int(round(res["duration"] * fps)),
        }
        res["video"]["copy_safe"] = depth == 8 or trc != "unknown"
        res["video"]["encoder"] = (
            "hevc_nvenc -profile:v main10 -pix_fmt p010le"
            if (depth >= 10 or trc in ("arib-std-b67", "smpte2084"))
            else "hevc_nvenc -profile:v main -pix_fmt yuv420p")

    if a:
        res["audio"] = {"codec": a.get("codec_name"),
                        "sample_rate": int(a.get("sample_rate", 0) or 0),
                        "channels": a.get("channels"),
                        "layout": a.get("channel_layout")}
    return res


def measure_peak(path):
    # volumedetect 的结果打在 stderr，run() 只回 stdout，这里单独抓
    import subprocess
    p = subprocess.run([ffmpeg(), "-hide_banner", "-nostats", "-i", path,
                        "-af", "volumedetect", "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    text = p.stderr
    out = {}
    for key in ("mean_volume", "max_volume"):
        m = re.search(rf"{key}:\s*(-?[\d.]+) dB", text)
        if m:
            out[key] = float(m.group(1))
    m = re.search(r"histogram_0db:\s*(\d+)", text)
    if m:
        out["clipped_samples"] = int(m.group(1))
    return out


def keyframes(path):
    out = run([ffprobe(), "-v", "error", "-skip_frame", "nokey",
               "-select_streams", "v:0",
               "-show_entries", "frame=best_effort_timestamp_time",
               "-of", "csv=p=0", path])
    return [float(x) for x in out.split() if x and x != "N/A"]


def nearest_kf(ts_list, t):
    return min(ts_list, key=lambda x: abs(x - t))


def main():
    setup_io()
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("--peak", action="store_true", help="测量音量峰值（较慢）")
    ap.add_argument("--at", nargs="*", type=float,
                    help="候选切点（秒），检查离最近关键帧多远")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    r = analyze(args.input)
    if args.at:
        kfs = keyframes(args.input)
        shown = kfs if len(kfs) <= 8 else kfs[::max(1, len(kfs) // 8)][:8]
        r["keyframe_count"] = len(kfs)
        r["keyframes_sample"] = [round(k, 3) for k in shown]
        r["cut_check"] = []
        for t in args.at:
            k = nearest_kf(kfs, t)
            r["cut_check"].append({"at": t, "nearest_keyframe": round(k, 3),
                                   "delta_ms": round((t - k) * 1000),
                                   "copy_ok": abs(t - k) <= 0.034})
    if args.peak:
        r["peak"] = measure_peak(args.input)

    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return

    v = r.get("video", {})
    print(f"文件      {r['file']}")
    print(f"时长      {r['duration']:.3f}s ({fmt_time(r['duration'])})   "
          f"码率 {r['bitrate'] / 1e6:.2f} Mbps")
    if v:
        print(f"画面      {v['width']}x{v['height']} @ {v['fps']}fps  "
              f"{v['codec']} {v['pix_fmt']} ({v['bit_depth']}bit)  "
              f"{v['frames_total']} 帧")
        print(f"色彩      {v['hdr']}  primaries={v['color_primaries']} "
              f"trc={v['color_transfer']} space={v['colorspace']} "
              f"range={v['color_range']}"
              + ("  [含 Dolby Vision]" if v["dolby_vision"] else ""))
        print(f"建议编码  {v['encoder']}")
    if "audio" in r:
        a = r["audio"]
        print(f"音频      {a['codec']} {a['sample_rate']}Hz "
              f"{a['layout'] or str(a['channels']) + 'ch'}")
    if "peak" in r:
        p = r["peak"]
        print(f"电平      均值 {p.get('mean_volume')} dBFS  "
              f"峰值 {p.get('max_volume')} dBFS"
              + (f"  削波样本 {p['clipped_samples']}"
                 if p.get("clipped_samples") else ""))
    if "cut_check" in r:
        print("\n切点检查（距离关键帧 ≤1 帧才可 -c:v copy）：")
        for c in r["cut_check"]:
            flag = "可直拷" if c["copy_ok"] else "需重编码"
            print(f"  {c['at']:>8.3f}s  最近关键帧 {c['nearest_keyframe']:>8.3f}s"
                  f"  偏差 {c['delta_ms']:>+6d} ms  → {flag}")


if __name__ == "__main__":
    main()
