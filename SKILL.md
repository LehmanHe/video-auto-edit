---
name: video-auto-edit
description: 用 ffmpeg + Demucs + faster-whisper + libass 搭建可复现的自动剪辑流水线，处理演奏、口播、录屏、vlog 类长视频：素材体检、多轨音画对齐、音轨分离与混音、去头去尾、按静音段与场景变化自动定位卡顿并音画同剪、语音转写打轴、生成并烧录 HDR 字幕、成片自检。当用户提出"自动剪辑/剪这段视频/去掉前30秒/去掉中间卡顿停顿/音画对齐/人声小一点吉他突出/加歌曲字幕/加片头/导出 HDR 视频"等需求，或提供了一个视频文件加一段自然语言剪辑要求时使用。
agent_created: true
---

# 自动化视频剪辑

## 概述

把剪辑从"手动点软件"变成"可复现的命令"。核心是把剪辑里所有能变成数字的判断交给程序（时长、关键帧、静音段、场景差异、电平、偏移量、峰值），人只保留审美判断（留哪个停顿、什么风格）。

## 五条硬原则

1. **先量化，再动手。** 任何"这里不连贯""声音太小""字幕没显出来"的结论都必须来自测量值，不靠听感或肉眼看截图。
2. **能直拷就不重编码。** 只切画面且切点在关键帧上时用 `-c:v copy`，零损失；一旦要转场、缩放、叠加才进编码器。
3. **音画必须同切。** 视频和音频共用同一套时间点，滤镜里成对使用 `trim/atrim`，任何一边单独剪都会漂移。
4. **每步落盘成脚本。** 中间产物和命令都写进文件，改一个参数能重跑，不要一次性 shell 拼到底。
5. **产物必须过闸门。** 每一步结束都测量（时长/峰值/帧/标记），不合格立刻停下修，不把错误往下传播。

## 流水线决策树

```
用户给了视频 + 剪辑要求
  │
  ├─ 第0步 素材体检 ──→ 拿到 fps/时长/色域/HDR/音轨/是否可直拷
  │
  ├─ 有独立录音轨要合回视频？ ──是──→ 第1步 音画对齐（算偏移，别手调）
  │
  ├─ 需要改人声/乐器比例？ ──是──→ 第2步 分离 + 混音 + 限幅
  │
  ├─ 要去头/去尾/去中间停顿？ ──是──→ 第3步 定位切点（静音 or 场景差异）
  │                                      └→ 第4步 生成 trim/concat 并执行
  │
  ├─ 要字幕/歌词？ ──是──→ 第5步 转写打轴 → 生成 ASS → 第6步 烧录
  │
  └─ 第7步 成片自检（时长/峰值/HDR标记/抽帧）→ 交付
```

## 第 0 步 素材体检

```bash
python scripts/probe_media.py "输入.mp4"
```

输出关键字段与**判断结论**：

| 字段 | 含义与用法 |
|---|---|
| `color_transfer` | `arib-std-b67` = HLG HDR，`smpte2084` = PQ HDR，`bt709` = SDR |
| `pix_fmt` | `yuv420p10le` 说明是 10bit，重编码要 `p010le` + `main10` |
| `r_frame_rate` | 定切点用，30fps 时 1 帧 = 33.3ms，切点必须落在帧号上 |
| 关键帧表 | 只在关键帧处才能 `copy` 直拷，见 `references/ffmpeg-recipes.md#关键帧直拷` |

**不要跳过这一步**：色域判断错会导致导出后整片发灰或过曝，属于不可逆返工。

## 第 1 步 音画对齐

视频内录声音和单独录音之间必然有偏移（快门延迟、设备启动差），量级几十毫秒到几百毫秒。用互相关求，不要靠耳朵拖。

```bash
python scripts/align_audio.py "视频.mp4" "录音.wav" --approx-start 205
```

返回 `offset_ms`（录音相对视频的偏移）与 `speed_ratio`（0.999x 这类极小速度差）以及 `corr`（相关系数，>0.7 可信，<0.4 视为失败需换参考段）。把这两个数喂给后续混音/切片，后续所有时间都基于修正后的时间轴。

详见 `references/alignment.md`。

## 第 2 步 音轨分离与混音

```bash
python scripts/mix_audio.py "录音.wav" --vocals-db -3 --instrument-db +13 \
    --target-peak -1.5 --out mix.wav
```

- 用 Demucs `htdemucs` 分两轨（vocals / no_vocals），再按用户口语化要求换算成 dB（"人声小一点" ≈ −3dB，"吉他突出" ≈ +10~+15dB）。
- 混完过限幅器，把峰值压到目标（−1 ~ −1.5 dBFS），不削波。
- **乐器增益远大于人声时**，先衰减人声再提乐器，避免整体爆掉后限幅把乐器也压平。

## 第 3 步 定位切点（这是"自动剪辑"的核心）

两个证据源，单独用都会误判，必须交叉验证：

**A. 静音段（适合口播、演奏换句）**

```bash
ffmpeg -i in.mp4 -af silencedetect=noise=-35dB:d=0.25 -f null -
```

得到成对的 `silence_start/silence_end`，取中点做切点，切点两侧各留 60–120ms 余量以免吃掉起音的包络。

**B. 场景差异（适合判断画面是否静止）**

```bash
ffmpeg -i in.mp4 -vf "select='gt(scene,0.003)',showinfo" -f null -
```

`scene` 分数 0.003–0.02 且画面静止 → 这段确实是"停在那里没动"，可以安全剪。分数突然升高说明有动作，**不可剪**。

**C. 关键帧（决定能否直拷）**

```bash
ffprobe -v error -skip_frame nokey -select_streams v -show_entries frame=pkt_pts_time -of csv=p=0 in.mp4
```

**规则**：切点离最近关键帧超过 2 帧就别想直拷了，直接走重编码（见第 4 步），省下来的折腾时间比画质重要。

**规则**：单次剪掉的时长 < 0.15s 不要剪——听感上会变成一个"咔哒"，比停顿更糟。

## 第 4 步 生成剪切并执行

把切点写成 JSON，交给脚本生成滤镜，不要手写 8 段 concat：

```json
{
  "input": "E:/video/in.mp4",
  "fps": 30,
  "segments": [[0, 226], [235, 583], [591, 632]],
  "audio_source": "mix.wav",
  "audio_segments": [[0, 7.533], [7.833, 19.433], [19.7, 21.067]]
}
```

```bash
python scripts/build_cut.py cuts.json --out out.mp4 --encoder nvenc
```

脚本会自动：校验段不重叠、把帧号与秒对齐、生成成对的 `trim/atrim`、`concat=n=N`、加 `-2dB` 音量余量防拼接过冲、按源色域自动打 HDR 标记。参数档位见 `references/ffmpeg-recipes.md#编码档位`。

## 第 5 步 转写与字幕

```bash
python scripts/transcribe.py "mix.wav" --language zh --out subs.srt
```

- 用 faster-whisper `medium`，中文识别质量与速度平衡点最好。
- **唱腔/歌声必须 `vad_filter=False`**，VAD 会把整句当噪声砍掉，这是最常见的"只剩字幕没有字"故障。
- 时间戳只作参考，歌词要按原曲节奏二次校正；ASR 对拉长音普遍提前。

生成 ASS（含片头卡与样式）：

```bash
python scripts/subs.py build --srt subs.srt --style cartoon --title "歌名" \
    --subtitle "弹唱：XX" --date "2026年12月13日" --out subs.ass
```

样式规范（颜色字节序、描边、逐字弹跳、装饰缎带）见 `references/subtitle-ass.md`。**颜色一律按像素采样核验**，肉眼判断红色/橙色误差极大。

## 第 6 步 烧录

```bash
python scripts/subs.py burn --video cut.mp4 --ass subs.ass --out final.mp4
```

libass 烧字幕会强制全片重编码，HDR 参数必须显式带上（脚本已内置）。需要单独确认时用 `references/ffmpeg-recipes.md#hdr-烧字幕`。

## 第 7 步 成片自检（必做）

```bash
python scripts/qc.py final.mp4 --expect-duration 106.6 --expect-peak -1.5
```

检查项与阈值：

| 项目 | 通过标准 | 不通过怎么办 |
|---|---|---|
| 时长 | 与预期差 < 0.1s | 检查 concat 段数与 atrim 端点 |
| 音频峰值 | −3 ~ −0.3 dBFS，不超 0 | AAC 编码会过冲，回退 −0.5dB 重新编码 |
| HDR 标记 | 与源一致 | 补 `-color_primaries/-color_trc` |
| 抽帧画面 | 字幕在框内、无裁切 | 调 `\pos` 或 `MarginV` |
| 音画同步 | 拍手/重音对得上 | 回第 1 步重算偏移 |

## 交付话术

交付时必须说清三件事：**做了什么（量化：剪掉几处几秒）、怎么验证的（峰值/时长/标记）、哪些是审美选择需要人确认**。不要把"我剪好了"当结论。

## 资源

- `scripts/probe_media.py` — 素材体检与可直拷判定
- `scripts/align_audio.py` — 互相关音画对齐
- `scripts/mix_audio.py` — Demucs 分离 + 增益 + 限幅
- `scripts/build_cut.py` — 切点校验 + 滤镜生成 + 编码
- `scripts/transcribe.py` — 语音转写打轴
- `scripts/subs.py` — ASS 生成与烧录
- `scripts/qc.py` — 成片质检
- `references/ffmpeg-recipes.md` — 关键命令片段
- `references/alignment.md` — 对齐算法与排错
- `references/subtitle-ass.md` — ASS 样式与动效规范
- `references/pitfalls.md` — 踩过的坑与规避
