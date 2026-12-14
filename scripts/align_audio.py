#!/usr/bin/env python3
"""音画对齐：用波形包络互相关求"视频时间 → 录音时间"的线性映射。

原理：视频内录声和独立录音是同一段演奏的两个采样，包络高度相关。
      对录音做微小速度拉伸后与视频包络做归一化互相关，峰值位置即偏移，
      峰值高度即置信度。

用法:
  python align_audio.py 视频.mp4 录音.wav --ref-start 205
  python align_audio.py 视频.mp4 录音.wav                  # 全量搜索

输出:
  ref_time = A + B * video_time     (A 秒, B 无量纲, 通常 0.995~1.005)
"""
import argparse
import json
import subprocess
import sys

import numpy as np

from _common import ffmpeg, setup_io

SR = 16000
HOP = 0.010          # 包络步长 10ms → 100 帧/秒


def decode_mono(path, start=None, duration=None):
    cmd = [ffmpeg(), "-hide_banner", "-v", "error"]
    if start:
        cmd += ["-ss", f"{start:.3f}"]
    if duration:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += ["-i", path, "-vn", "-ac", "1", "-ar", str(SR),
            "-f", "f32le", "-"]
    p = subprocess.run(cmd, capture_output=True)
    if p.returncode != 0:
        sys.exit("[错误] 解码失败: " + p.stderr.decode("utf-8", "replace")[-400:])
    return np.frombuffer(p.stdout, dtype=np.float32)


def envelope(x):
    step = int(SR * HOP)
    n = len(x) // step
    if n < 4:
        sys.exit("[错误] 音频过短，无法计算包络")
    frames = x[:n * step].reshape(n, step)
    env = np.sqrt((frames ** 2).mean(axis=1) + 1e-12)
    # 微分包络更抗整体音量差，对齐更锐利
    d = np.diff(env, prepend=env[0])
    return np.maximum(d, 0)


def ncc(v, r):
    """归一化互相关，返回 (lags, scores)，lag 含义：v[i] ≈ r[i-lag]。"""
    n = len(v) + len(r) - 1
    size = 1 << (n - 1).bit_length()
    fv = np.fft.rfft(v - v.mean(), size)
    fr = np.fft.rfft((r - r.mean())[::-1], size)
    corr = np.fft.irfft(fv * fr, size)[:n]
    lags = np.arange(n) - (len(r) - 1)

    cs = np.concatenate(([0.0], np.cumsum(v ** 2)))
    cr = np.concatenate(([0.0], np.cumsum((r - r.mean()) ** 2)))
    out_lags, out_scores = [], []
    for lag, c in zip(lags, corr):
        i0, i1 = max(0, lag), min(len(v), lag + len(r))
        if i1 - i0 < len(r) * 0.55:      # 重叠不足 55% 的结果不可信
            continue
        e_v = cs[i1] - cs[i0]
        e_r = cr[i1 - lag] - cr[i0 - lag]
        if e_v <= 0 or e_r <= 0:
            continue
        out_lags.append(lag)
        out_scores.append(c / np.sqrt(e_v * e_r))
    return np.array(out_lags), np.array(out_scores)


def resample(env, ratio):
    """ratio 秒的录音对应 1 秒视频：把包络重采样到 len*ratio。"""
    target = max(8, int(round(len(env) * ratio)))
    return np.interp(np.linspace(0, len(env) - 1, target),
                     np.arange(len(env)), env)


def best_for_ratio(v, r, ratio):
    lags, scores = ncc(v, resample(r, ratio))
    if len(scores) == 0:
        return 0.0, 0, -1e9
    k = int(np.argmax(scores))
    peak = scores[k]
    # 抛物线插值细化到亚帧
    if 0 < k < len(scores) - 1:
        y0, y1, y2 = scores[k - 1], scores[k], scores[k + 1]
        denom = (y0 - 2 * y1 + y2)
        if abs(denom) > 1e-12:
            peak_lag = lags[k] + 0.5 * (y0 - y2) / denom
        else:
            peak_lag = float(lags[k])
    else:
        peak_lag = float(lags[k])
    return peak, peak_lag, scores[k]


def local_confidence(v, r, lag, win=10.0):
    """长窗口 NCC 会被人声/环境差异稀释，改用若干 10s 短窗的局部相关。

    返回 (中位数, 最大值)：中位数反映"整体像不像"，最大值证明"确实对上了"。
    摄影机内置麦与线路录音的电平/压缩特性不同，中位数 0.3~0.5 属正常，
    只要有一个窗口明显突出即说明对齐成立。
    """
    w = int(win / HOP)
    lag = int(round(lag))
    scores = []
    starts = np.linspace(0, max(0, len(v) - w), 7).astype(int)
    for i0 in starts:
        seg = v[i0:i0 + w]
        j0 = i0 - lag
        if j0 < 0 or j0 + w > len(r) or seg.std() < 1e-9:
            continue
        ref_seg = r[j0:j0 + w]
        if ref_seg.std() < 1e-9:
            continue
        a = (seg - seg.mean()) / seg.std()
        b = (ref_seg - ref_seg.mean()) / ref_seg.std()
        scores.append(float((a * b).mean()))
    if not scores:
        return 0.0, 0.0
    return float(np.median(scores)), float(np.max(scores))


def align(video_audio, ref, ref_start=0.0, search=None):
    v = envelope(video_audio)
    r = envelope(ref)
    coarse = [round(x, 4) for x in np.arange(0.995, 1.0051, 0.001)]
    results = []
    for ratio in coarse:
        _, lag, score = best_for_ratio(v, r, ratio)
        results.append((score, ratio, lag))
    results.sort(reverse=True)
    _, r0, _ = results[0]
    fine = [round(x, 5) for x in np.arange(r0 - 0.0012, r0 + 0.0013, 0.0002)]
    scored = []
    for ratio in fine:
        _, lag, score = best_for_ratio(v, r, ratio)
        scored.append((score, ratio, lag))
    scored.sort(reverse=True)
    score, ratio, lag = scored[0]

    # v[i] ≈ r'[i-lag]  →  video_t ≈ (ref_off - lag*HOP)*? 推导：
    # r'[u] = r(u*ratio)，对齐 v[t] = r'[t - lag]
    # ⇒ r 内时间 = (t - lag)*ratio，绝对录音时间 = ref_start + (t - lag)*ratio
    A = ref_start - lag * HOP * ratio
    conf_med, conf_max = local_confidence(v, r, lag)
    return {"ratio": ratio, "lag_frames": lag, "corr": float(score),
            "corr_local": conf_med, "corr_best": conf_max,
            "A": A, "B": ratio,
            "video_dur": len(video_audio) / SR,
            "ref_dur": len(ref) / SR,
            "ref_start": ref_start}


def main():
    setup_io()
    ap = argparse.ArgumentParser()
    ap.add_argument("video", help="含音轨的视频（或视频音轨 wav）")
    ap.add_argument("ref", help="独立录音（通常更长）")
    ap.add_argument("--ref-start", type=float, default=0.0,
                    help="录音中大概的起点（秒），缩小搜索范围")
    ap.add_argument("--ref-len", type=float, default=None,
                    help="从 ref-start 起截取多长做搜索，默认取视频时长×1.15")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    v = decode_mono(args.video)
    dur = len(v) / SR
    ref_len = args.ref_len or dur * 1.15 + 5
    r = decode_mono(args.ref, start=args.ref_start or None, duration=ref_len)
    res = align(v, r, args.ref_start)

    print(f"视频音轨  {res['video_dur']:.3f}s    录音段  {res['ref_dur']:.3f}s "
          f"(起点 {args.ref_start:.3f}s)")
    print(f"速度比    {res['B']:.6f}    (1 秒视频 = {res['B']:.4f} 秒录音)")
    med, mx = res["corr_local"], res["corr_best"]
    if mx > 0.55 and med > 0.25:
        verdict = "可信"
    elif mx > 0.35:
        verdict = "基本可信，建议抽 1 分钟人工核听"
    else:
        verdict = "不可信：很可能对错了段落，检查 --ref-start"
    print(f"置信度    局部中位 {med:.3f} / 最佳 {mx:.3f}"
          f"（全局 {res['corr']:.3f}）→ {verdict}")
    print(f"映射      ref_time = {res['A']:+.4f} + {res['B']:.6f} * video_time")
    print(f"等价      video_time = (ref_time {res['A']:+.4f}) / {res['B']:.6f}")
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
