#!/usr/bin/env python3
"""语音转写打轴（faster-whisper）。

歌词/唱腔必须关掉 VAD，否则整句会被当噪声丢掉——这是最常见的"字幕空白"故障。

用法:
  python transcribe.py mix.wav --language zh --out subs.srt
  python transcribe.py mix.wav --model large-v3 --vad --initial-prompt "暖暖"
"""
import argparse
import os
import subprocess
import sys

from _common import ffmpeg, setup_io


def fmt_ts(sec):
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def load_audio_16k(path):
    """av 与部分环境不兼容时，退回 ffmpeg 解码成 numpy 数组。"""
    import numpy as np
    cmd = [ffmpeg(), "-hide_banner", "-v", "error", "-i", path,
           "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"]
    p = subprocess.run(cmd, capture_output=True)
    if p.returncode != 0:
        sys.exit("[错误] 解码失败: " + p.stderr.decode("utf-8", "replace")[-400:])
    return np.frombuffer(p.stdout, dtype=np.float32).copy()


def main():
    setup_io()
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("--out", default=None)
    ap.add_argument("--model", default="medium",
                    help="模型名或本地模型目录（离线环境必须给目录）")
    ap.add_argument("--model-dir", default=os.environ.get("WHISPER_MODEL_DIR"),
                    help="模型根目录；会在其下找 <model> 子目录")
    ap.add_argument("--language", default="zh")
    ap.add_argument("--device", default="auto", choices=["auto", "cpu", "cuda"])
    ap.add_argument("--vad", action="store_true",
                    help="开启 VAD 过滤（口播可用；唱歌务必关闭）")
    ap.add_argument("--initial-prompt", default=None,
                    help="提示词，显著改善人名/歌名词汇准确率")
    ap.add_argument("--max-chars", type=int, default=18,
                    help="单行最大字数，超出自动断句")
    args = ap.parse_args()

    try:
        from faster_whisper import WhisperModel
    except ImportError:
        sys.exit("[错误] 未安装 faster-whisper：pip install faster-whisper")

    # 解析模型位置：目录优先，避免离线环境触发下载
    model_ref = args.model
    if os.path.isdir(model_ref):
        pass
    elif args.model_dir and os.path.isdir(os.path.join(args.model_dir, args.model)):
        model_ref = os.path.join(args.model_dir, args.model)

    device = args.device
    compute = "int8"
    if device in ("auto", "cuda"):
        try:
            import torch  # noqa
            if torch.cuda.is_available():
                device, compute = "cuda", "float16"
            else:
                device = "cpu"
        except Exception:
            device = "cpu"

    print(f"模型 {model_ref}  device={device}  compute={compute}  "
          f"VAD={'开' if args.vad else '关'}")
    try:
        model = WhisperModel(model_ref, device=device, compute_type=compute)
    except Exception as e:
        sys.exit(f"[错误] 加载模型失败（{type(e).__name__}: {e}）\n"
                 f"       离线环境请用 --model <本地模型目录> 或设置 "
                 f"WHISPER_MODEL_DIR，不要让它走网络下载")

    kwargs = dict(language=args.language, vad_filter=args.vad,
                  beam_size=5, condition_on_previous_text=False)
    if args.initial_prompt:
        kwargs["initial_prompt"] = args.initial_prompt

    try:
        segments, info = model.transcribe(args.input, **kwargs)
        segs = list(segments)
    except Exception as e:
        print(f"  [警告] 直接转写失败（{type(e).__name__}: {e}），"
              f"改用 numpy 数组重试")
        audio = load_audio_16k(args.input)
        segments, info = model.transcribe(audio, **kwargs)
        segs = list(segments)

    if not segs:
        sys.exit("[错误] 没有识别到任何语句：检查 VAD 是否误开、音量是否过低")

    out = args.out or os.path.splitext(args.input)[0] + ".srt"
    with open(out, "w", encoding="utf-8") as f:
        for i, s in enumerate(segs, 1):
            text = s.text.strip()
            if not text:
                continue
            f.write(f"{i}\n{fmt_ts(s.start)} --> {fmt_ts(s.end)}\n{text}\n\n")

    dur = segs[-1].end
    coverage = sum(s.end - s.start for s in segs) / max(dur, 1e-6)
    print(f"\n识别 {len(segs)} 句，覆盖 {dur:.1f}s（有字比例 {coverage:.0%}）")
    for s in segs[:8]:
        print(f"  {s.start:7.2f} → {s.end:7.2f}  {s.text.strip()}")
    if len(segs) > 8:
        print(f"  ... 共 {len(segs)} 句")
    print(f"\n输出 {out}")
    if coverage < 0.25:
        print("[提醒] 有字比例过低，若是唱歌请确认已关闭 --vad")


if __name__ == "__main__":
    main()
