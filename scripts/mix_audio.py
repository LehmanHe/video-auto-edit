#!/usr/bin/env python3
"""音轨分离 + 分轨增益 + 峰值归一/软限幅。

把用户口语要求换算成 dB：人声小一点 ≈ -3dB，吉他突出 ≈ +10~+15dB。

用法:
  python mix_audio.py 录音.wav --vocals-db -3 --instrument-db +13 --out mix.wav
  python mix_audio.py 录音.wav --no-separate --gain-db +2 --out mix.wav
  python mix_audio.py 录音.wav --analyze-only          # 只报电平，不混音

依赖 Demucs（可选）。未安装或不想等时用 --no-separate 走单轨增益。
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile

import numpy as np

from _common import ffmpeg, run, setup_io

SR = 48000


def decode(path):
    """解码为 (n, 2) float32。"""
    cmd = [ffmpeg(), "-hide_banner", "-v", "error", "-i", path,
           "-vn", "-ac", "2", "-ar", str(SR), "-f", "f32le", "-"]
    p = subprocess.run(cmd, capture_output=True)
    if p.returncode != 0:
        sys.exit("[错误] 解码失败: " + p.stderr.decode("utf-8", "replace")[-400:])
    x = np.frombuffer(p.stdout, dtype=np.float32)
    return x.reshape(-1, 2).copy()


def write_wav(x, path):
    pcm = np.clip(x, -1.0, 1.0).astype(np.float32).tobytes()
    cmd = [ffmpeg(), "-hide_banner", "-y", "-v", "error",
           "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-",
           "-c:a", "pcm_s24le", path]
    p = subprocess.run(cmd, input=pcm, capture_output=True)
    if p.returncode != 0:
        sys.exit("[错误] 写 wav 失败: " + p.stderr.decode("utf-8", "replace")[-400:])


def rms_db(x):
    r = float(np.sqrt(np.mean(x.astype(np.float64) ** 2) + 1e-15))
    return 20 * np.log10(r)


def peak_db(x):
    p = float(np.max(np.abs(x)) + 1e-15)
    return 20 * np.log10(p)


def separate(path, outdir, demucs_python, device):
    cmd = [demucs_python, "-m", "demucs", "-n", "htdemucs",
           "--two-stems", "vocals", "-o", outdir, "--device", device, path]
    print("  → 分离中（首次会下载模型，之后约 1~3 分钟）...")
    run(cmd, quiet=False)
    stem_dir = os.path.join(outdir, "htdemucs",
                            os.path.splitext(os.path.basename(path))[0])
    vocals = os.path.join(stem_dir, "vocals.wav")
    music = os.path.join(stem_dir, "no_vocals.wav")
    if not (os.path.isfile(vocals) and os.path.isfile(music)):
        sys.exit(f"[错误] 未找到分离结果，检查 {stem_dir}")
    return vocals, music


def soft_limit(x, ceiling):
    """峰值归一 + 软膝限幅：超过 0.95*ceiling 的部分用 tanh 平滑压回，绝不越界。"""
    pk = float(np.max(np.abs(x)) + 1e-15)
    x = x * (ceiling / pk)
    knee = 0.95 * ceiling
    over = np.abs(x) > knee
    if np.any(over):
        excess = (np.abs(x[over]) - knee) / (ceiling - knee)
        shaped = knee + (ceiling - knee) * np.tanh(excess)
        x[over] = np.sign(x[over]) * shaped
    return x


def main():
    setup_io()
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("--out", default=None)
    ap.add_argument("--vocals-db", type=float, default=0.0)
    ap.add_argument("--instrument-db", type=float, default=0.0)
    ap.add_argument("--gain-db", type=float, default=0.0,
                    help="--no-separate 时的整体增益")
    ap.add_argument("--target-peak", type=float, default=-1.5,
                    help="dBFS，默认 -1.5（AAC 编码会过冲约 0.5dB）")
    ap.add_argument("--no-separate", action="store_true")
    ap.add_argument("--analyze-only", action="store_true")
    ap.add_argument("--demucs-python", default=sys.executable,
                    help="装了 demucs 的 python，例如 D:/Programs/audio-ml/venv/Scripts/python.exe")
    ap.add_argument("--device", default="cpu", choices=["cpu", "cuda"])
    ap.add_argument("--keep-stems", action="store_true")
    args = ap.parse_args()

    if not args.out and not args.analyze_only:
        base, _ = os.path.splitext(args.input)
        args.out = base + "_mix.wav"

    print(f"读入 {args.input}")
    x = decode(args.input)
    dur = len(x) / SR
    print(f"  {dur:.2f}s  {SR}Hz stereo  峰值 {peak_db(x):.1f} dBFS  "
          f"RMS {rms_db(x):.1f} dBFS")

    if args.analyze_only:
        return

    if args.no_separate:
        mix = x * (10 ** (args.gain_db / 20))
        print(f"单轨模式：整体增益 {args.gain_db:+.1f} dB")
    else:
        tmp = tempfile.mkdtemp(prefix="demucs_")
        try:
            vocals_p, music_p = separate(args.input, tmp,
                                         args.demucs_python, args.device)
            v = decode(vocals_p)
            m = decode(music_p)
            n = min(len(v), len(m), len(x))
            v, m = v[:n], m[:n]
            print(f"  人声 峰值 {peak_db(v):6.1f}  RMS {rms_db(v):6.1f} dBFS  "
                  f"→ {args.vocals_db:+.1f} dB")
            print(f"  伴奏 峰值 {peak_db(m):6.1f}  RMS {rms_db(m):6.1f} dBFS  "
                  f"→ {args.instrument_db:+.1f} dB")
            mix = v[:n] * (10 ** (args.vocals_db / 20)) + \
                m[:n] * (10 ** (args.instrument_db / 20))
        finally:
            if not args.keep_stems:
                shutil.rmtree(tmp, ignore_errors=True)

    ceiling = 10 ** (args.target_peak / 20)
    before = peak_db(mix)
    mix = soft_limit(mix, ceiling)
    after = peak_db(mix)
    print(f"限幅  {before:+.2f} → {after:+.2f} dBFS (目标 {args.target_peak:+.1f})")

    write_wav(mix, args.out)
    print(f"输出  {args.out}  ({os.path.getsize(args.out) / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
