# ASS 字幕样式与动效

## 颜色是 BGR，不是 RGB

ASS 颜色格式 `&HAABBGGRR`：先 alpha，再 **蓝、绿、红**，全部十六进制两位。写反了会出现"要橙色出蓝色"。

```python
# 转换函数
def ass_color(hex_rgb, alpha=0):
    h = hex_rgb.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return f"&H{alpha:02X}{b:02X}{g:02X}{r:02X}"

# #FFD24A（橙黄）→ &H004AD2FF
```

alpha：`00` 完全不透明，`80` 约 50% 透明，`FF` 全透明。常用半透明值换算：

| 不透明度 | alpha 字节 |
|---|---|
| 43% | `8C` |
| 39% | `96` |
| 28% | `B4` |

**配色一律用像素采样验证**，不要凭肉眼判断截图里的颜色——HDR 素材经色调映射后橙黄会偏红。

## Style 行字段顺序（不可错位）

```
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour,
        OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut,
        ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow,
        Alignment, MarginL, MarginR, MarginV, Encoding
```

- `BorderStyle=1` 描边+阴影；`=3` 是背景色块。
- `Alignment`：1–3 底部，4–6 中部，7–9 顶部；数字 2 = 底部居中，5 = 正中。
- `Outline`/`Shadow` 单位是像素，在 PlayRes 坐标系里。1080p 下正文描边 2–3、卡通 4–6。
- `MarginV` 对底部对齐是"距底距离"，卡通字幕建议 100–140 避开腹部/手部。

## 必须写的头部项

```
PlayResX: 1920
PlayResY: 1080
WrapStyle: 2                # 只有 \N 才换行，避免自动折行破坏排布
ScaledBorderAndShadow: yes  # 缩放时描边跟着缩放，否则小窗播放描边会没
YCbCr Matrix: TV.2020       # HDR 素材写成 TV.2020，SDR 写 TV.709
```

漏 `ScaledBorderAndShadow: yes` 是最常见的"预览好看、导出后描边消失"原因。

## 逐字弹跳（卡通字幕核心）

思路：**一个字一个事件**，用 `\an5`（锚点居中）+ `\pos(x,y)` 把每个字固定到自己那一格，再各自做缩放动画。多个事件同时可见，视觉上就是"整句在弹"。

```
Dialogue: 0,0:00:01.00,0:00:03.50,Cartoon,,0,0,0,,{\an5\pos(751,905)\frz3.4\fscx55\fscy55\t(0,130,\fscx120\fscy120)\t(130,260,\fscx100\fscy100)}暖
```

要点：
- 逐字延迟 0.05–0.07s，太快看不出弹跳，太慢跟不上唱词。
- 起始 55% → 120% → 100%，两段 `\t` 连写，比单段更有"回弹"感。
- `\frz` 给 ±3～4° 的随机倾角，机械感立刻消失；用固定随机种子保证每次渲染一致。
- 定位横坐标要自己算：全角字宽约 1.0×字号，半角约 0.55×字号，累加后从 `画面宽/2 - 总宽/2` 起排。

用 `\an5` 后 `\pos` 指的是**字的中心**，不是基线，纵坐标直接填"想要的中线位置"即可。

## 装饰元素

- 波浪、缎带一律做成**填充多边形**（上下边界闭合），不要用粗描边折线——折线在拐角处会断成一段一段。
- 用 `\p1` 进入绘图模式，`m` 起点、`l` 连线、`c` 贝塞尔，最后闭合；坐标基于 `\pos` 的原点。
- 淡入淡出用 `\fad(in,out)`，毫秒。片头卡常用 `\fad(600,800)`。

## 字体

系统没有圆体/卡通体时，从 `fonts.gstatic.com` 下载（直连可用，走代理反而容易 502），装到**用户字体目录**，无需管理员权限：

```
%LOCALAPPDATA%\Microsoft\Windows\Fonts\ZCOOLKuaiLe.ttf
HKCU\Software\Microsoft\Windows\CurrentVersion\Fonts  新增 "<名称> (TrueType)" = 文件名
```

常用可商用手写/卡通字体：站酷快乐体 `ZCOOL KuaiLe`、站酷庆科黄油体 `ZCOOL QingKe HuangYou`。ASS 里 `Fontname` 写字体内部名称（安装后右键属性可见），不是文件名。

libass 找不到字体会静默回退到默认黑体——**导出一帧看字形**是唯一可靠的验证方式。

## 时间戳

`H:MM:SS.cc`，**百分秒**（两位小数），不是 SRT 的毫秒。写成三位会解析失败且不报错。

## 歌词打轴的两条经验

1. ASR 的时间戳对拉长音普遍**提前 0.2–0.5s**，整句要往后推一点，尾字要延长到换气处。
2. 一句太长要拆：单行 14–18 全角字为宜，超过就按字数比例切分时长，不要均分。
