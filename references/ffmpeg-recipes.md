# ffmpeg 关键命令速查

路径含中文/空格时一律加引号；Git Bash 下给 ffmpeg 的输入路径用 `E:/x/y.mp4` 正斜杠形式。

## 素材探测

```bash
ffprobe -v error -print_format json -show_format -show_streams in.mp4
ffprobe -v error -select_streams v -show_entries stream=width,height,r_frame_rate,color_transfer,color_primaries,pix_fmt -of default=nw=1 in.mp4
```

## 关键帧直拷

```bash
# 列出关键帧时间（只解码 I 帧，很快）
ffprobe -v error -skip_frame nokey -select_streams v:0 \
  -show_entries frame=best_effort_timestamp_time -of csv=p=0 in.mp4

# 切点落在关键帧上 → 无损直拷
ffmpeg -ss 30.796 -to 106.589 -i in.mp4 -c copy -movflags +faststart out.mp4
```

`-ss` 放在 `-i` **前**是快速定位（时间戳归零，适合直拷），放在 `-i` **后**是精确解码定位。**取某一帧截图时不要用 `-ss`**，用 `select`：

```bash
ffmpeg -i in.mp4 -vf "select='eq(n\,900)'" -frames:v 1 f.png
```

## 多段剪切（音画同剪）

```bash
ffmpeg -y -i in.mp4 -i mix.wav -filter_complex "\
[0:v]trim=start=0:end=7.533,setpts=PTS-STARTPTS[v0];\
[0:v]trim=start=7.833:end=19.433,setpts=PTS-STARTPTS[v1];\
[v0][v1]concat=n=2:v=1:a=0[vcat];\
[1:a]atrim=start=0:end=7.533,asetpts=PTS-STARTPTS[a0];\
[1:a]atrim=start=7.833:end=19.433,asetpts=PTS-STARTPTS[a1];\
[a0][a1]concat=n=2:v=0:a=1,volume=-2dB[acat]" \
  -map "[vcat]" -map "[acat]" -c:v hevc_nvenc ... out.mp4
```

- `setpts=PTS-STARTPTS` / `asetpts=PTS-STARTPTS` 必须写，否则拼出来时间戳错乱。
- 拼接头给 `-2dB` 余量，防止两段峰值叠加过冲；成片再统一归一到目标。
- 段数多时务必用 `build_cut.py` 生成，手写易错。

## 定位可剪点

```bash
# 静音段（口播、乐句间隙）
ffmpeg -i in.mp4 -af silencedetect=noise=-35dB:d=0.25 -f null -

# 画面变化（判断是否静止）
ffmpeg -i in.mp4 -vf "select='gt(scene,0.003)',showinfo" -f null -
```

两路结果交叉验证：静音 + 画面静止 才是真正可以剪掉的空隙；只有静音但画面在动，多半是在等和弦或准备动作，剪了会显得跳。

## 电平测量

```bash
ffmpeg -i in.wav -af volumedetect -f null -          # mean/max volume
ffmpeg -i in.mp4 -af ebur128=peak=true -f null -     # 响度 + 真峰值(dBTP)
ffmpeg -i in.wav -af astats=metadata=1 -f null -     # 更细的统计
```

`volumedetect` 的 `max_volume` 是采样峰值，**真实峰值（True Peak）要用 `ebur128=peak=true`**，AAC/Opus 编码后过冲主要看这个。

## 响度归一（两遍法）

```bash
# 第一遍：测
ffmpeg -i in.wav -af loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json -f null -
# 第二遍：用测得的 measured_* 值精确压
ffmpeg -i in.wav -af loudnorm=I=-14:TP=-1.5:LRA=11:measured_I=-19.6:measured_TP=-3.5:measured_LRA=12.6:measured_thresh=-29.9:linear=true -c:a pcm_s24le out.wav
```

## 编码档位

| 场景 | 参数 |
|---|---|
| HDR 10bit（HLG/PQ） | `-c:v hevc_nvenc -preset p7 -tune hq -cq 17 -profile:v main10 -pix_fmt p010le` |
| SDR 8bit 高质量 | `-c:v hevc_nvenc -preset p7 -tune hq -cq 19 -pix_fmt yuv420p` |
| 归档/最高画质 | `-c:v libx265 -crf 18 -preset slow`（慢 10 倍以上） |
| 快速预览 | `-c:v h264_nvenc -preset p4 -cq 23` |
| 音频 | `-c:a aac -b:a 320k -ar 48000`（音乐内容别低于 192k） |

HDR 必须同时打四个标记，缺一个播放器就会按 SDR 解释而发灰：

```bash
-color_primaries bt2020 -color_trc arib-std-b67 -colorspace bt2020nc -color_range tv
```

PQ(HDR10) 时把 `arib-std-b67` 换成 `smpte2084`。

## HDR 烧字幕

```bash
ffmpeg -y -i cut.mp4 -vf "ass='C\:/path/subs.ass'" \
  -c:v hevc_nvenc -preset p7 -tune hq -cq 17 -profile:v main10 -pix_fmt p010le \
  -color_primaries bt2020 -color_trc arib-std-b67 -colorspace bt2020nc -color_range tv \
  -c:a aac -b:a 320k -movflags +faststart final.mp4
```

filter 里的 Windows 路径要转义成 `C\:/path/x.ass`（盘符冒号前加反斜杠，斜杠统一用 `/`）。用 `-filter_complex` 时**必须显式 `-map "[v]" -map "0:a?"`**，否则音轨会丢。

## HLG → SDR 预览（色调映射）

```bash
-vf "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"
```

只用于自己看效果，交付仍用 HDR 原生版。直接给播放器看 HDR 会显得灰暗，容易误判"颜色不对"。

## 音频淡出与增益

```bash
-af "afade=t=out:st=105.05:d=1.54"      # 片尾淡出
-af "volume=-3dB"                        # 整轨增益
-af "atrim=start=1.5,asetpts=PTS-STARTPTS"
```

## 帧号 ↔ 时间

```
秒 = 帧号 / fps        帧号 = round(秒 * fps)
30fps：1 帧 = 33.3ms；24fps：1 帧 = 41.7ms
```

要求"去掉前 30 秒"时，**不要切在 30.000s**，先看静音段落在哪，切在静音段中点上，差个零点几秒肉眼看不出，听感却干净得多。
