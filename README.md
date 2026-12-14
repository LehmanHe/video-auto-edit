# video-auto-edit

**把手工剪辑变成一条可复现的命令。**
Turn video editing from "clicking around in an editor" into a reproducible command line.

用 ffmpeg + Demucs + faster-whisper + libass 搭一条自动剪辑流水线：素材体检 → 音画对齐 → 分轨混音 → 定位卡顿 → 音画同剪 → 转写打轴 → 生成并烧录字幕 → 成片自检。

适用于演奏、口播、录屏、vlog 这类**长镜头、少转场**的视频——也就是大部分"一个人对着镜头/乐器拍完"的内容。

---

## 它解决什么问题

剪一条 2 分钟的弹唱，用编辑器要 4 小时，卡点全在**用感觉代替测量**：

| 手工做法 | 这里的做法 |
|---|---|
| 拖时间轴来回听，找哪句唱塌了 | 静音段 + 场景差异双证据定位，输出候选切点 |
| 一句句对字幕，对到眼花 | 语音转写，自带逐句时间戳 |
| 导出才发现音画不同步 | 互相关算出偏移，精度到毫秒 |
| 凭眼睛判断颜色和音量对不对 | 像素采样 + 真峰值测量 |

这些不是审美问题，是测量问题。审美（留哪个停顿、什么风格）仍然留给人。

真实一次运行的数据：10 段拼接后时长误差 **0.000 s**，混音真峰值 **−1.60 dBFS**，音画对齐位置与独立滑窗验证完全一致。

---

## 流水线

```
用户给了视频 + 剪辑要求
  │
  ├─ 第0步 素材体检 ──→ fps / 时长 / 色域 / HDR / 音轨 / 能否无损直拷
  │
  ├─ 有独立录音要合回视频？ ─是→ 第1步 音画对齐（算偏移，别手调）
  │
  ├─ 要改人声/乐器比例？   ─是→ 第2步 分离 + 混音 + 限幅
  │
  ├─ 要去头/去尾/去停顿？  ─是→ 第3步 定位切点 → 第4步 生成并执行剪切
  │
  ├─ 要字幕/歌词？        ─是→ 第5步 转写打轴 → 生成 ASS → 第6步 烧录
  │
  └─ 第7步 成片自检（时长/峰值/HDR 标记/抽帧）→ 交付
```

五条硬原则：

1. **先量化，再动手**——"这里不连贯""声音太小"必须有测量值支撑。
2. **能直拷就不重编码**——切点在关键帧上时 `-c:v copy`，零损失。
3. **音画必须同切**——`trim/atrim` 成对使用，单边剪一定漂移。
4. **每步落盘成脚本**——改一个参数能重跑，不把 shell 拼到底。
5. **产物必须过闸门**——每步结束都测量，不合格立刻停下。

---

## 快速开始

```bash
# 0 体检
python scripts/probe_media.py input.mp4

# 1 对齐（视频内录声 vs 独立录音）
python scripts/align_audio.py video.mp4 rec.wav --approx-start 205

# 2 分轨混音（人声 −3dB，吉他 +13dB，峰值 −1.5dBFS）
python scripts/mix_audio.py rec.wav --vocals-db -3 --instrument-db +13 \
    --target-peak -1.5 --out mix.wav

# 3+4 剪切（切点写 JSON，脚本生成 trim/atrim + concat）
python scripts/build_cut.py cuts.json --out cut.mp4 --encoder nvenc

# 5 转写 + 生成字幕
python scripts/transcribe.py mix.wav --language zh --out subs.srt
python scripts/subs.py build --srt subs.srt --style cartoon \
    --title "歌名" --subtitle "弹唱：XX" --date "2026年12月13日" --out subs.ass

# 6 烧录
python scripts/subs.py burn --video cut.mp4 --ass subs.ass --out final.mp4

# 7 自检（不合格退出码 1）
python scripts/qc.py final.mp4 --expect-duration 106.6 --expect-peak -1.5
```

### 切点文件示例

```json
{
  "input": "E:/video/in.mp4",
  "fps": 30,
  "segments": [[0, 226], [235, 583], [591, 632]],
  "audio_source": "mix.wav",
  "audio_segments": [[0, 7.533], [7.833, 19.433], [19.7, 21.067]]
}
```

脚本会校验段不重叠、把帧号与秒对齐、生成成对的 `trim/atrim` 与 `concat`，并按源色域自动打 HDR 标记。

---

## 脚本

| 脚本 | 作用 |
|---|---|
| `probe_media.py` | 素材体检：HDR 类型、帧率、关键帧直拷判定、真峰值 |
| `align_audio.py` | 包络互相关对齐，输出 `ref_time = A + B × video_time` |
| `mix_audio.py` | Demucs 分轨 + dB 增益 + 软膝限幅 |
| `build_cut.py` | cuts.json → trim/atrim + concat，继承 HDR 标记 |
| `transcribe.py` | faster-whisper 转写打轴，av 不兼容时自动回退 numpy |
| `subs.py` | ASS 生成（elegant / cartoon / plain，逐字弹跳）与烧录 |
| `qc.py` | 成片质检：时长、真峰值、音画差、HDR 标记、抽帧 |

参考文档在 `references/`：ffmpeg 常用配方、对齐算法与排错、ASS 样式规范、踩坑清单。

---

## 环境依赖

- **ffmpeg**（建议 ≥ 6.0，带 libass；NVIDIA 显卡可加 `nvenc` 硬件编码）
- **Python 3.10+**，脚本仅依赖标准库 + `numpy`
- 可选：**Demucs 4.x**（分轨）、**faster-whisper**（转写）、**Pillow**（部分校验辅助）

```bash
pip install numpy
pip install demucs faster-whisper        # 需要分轨/字幕时
```

两个常见环境约定：

- `mix_audio.py` 的 `--demucs-python` 要指向装了 demucs 的解释器（可以用独立 venv）。
- `transcribe.py` 建议 `--model <本地模型目录>`，离线环境避免现场下载模型。

---

## 踩过的坑（都写进了脚本）

1. **烧字幕忘了 `-map 0:a?`**——用 `filter_complex` 却只映射视频，导出整片没声音。
2. **关键帧列表为了显示抽样**——"最近关键帧"算错，直拷判断全反。计算必须全量。
3. **只看全局相关系数判生死**——全局 0.345 像对错了段，其实局部窗口 0.643，对齐本来是对的。长窗口会稀释信号。
4. **唱腔用 VAD 过滤**——整句被当噪声砍掉，只剩字幕没有字。歌声必须 `vad_filter=False`。
5. **ASS 颜色是 BGR**——`&HAABBGGRR`，不是 RGB；肉眼判断颜色误差极大，一律像素采样。
6. **`-ss` 放在 `-i` 前取帧**——时间戳被归零，抽帧必须用 `select='eq(n,N)'`。

更多见 `references/pitfalls.md`。

---

## 作为 Agent Skill 使用

本仓库同时是一个 Skill 包：`SKILL.md` 是给 Agent 读的入口（含决策树与硬原则），`scripts/` 是可独立运行的零件。放进 `~/.workbuddy/skills/video-auto-edit/` 即可被自动加载。

## License

MIT
