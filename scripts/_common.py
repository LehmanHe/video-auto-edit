"""video-auto-edit 公共工具：二进制查找、命令执行、时间格式化。"""
import json
import os
import shutil
import subprocess
import sys


def setup_io():
    """Windows 控制台默认 GBK，统一改成 UTF-8，避免中文输出报错。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass


_BIN_CACHE = {}
_SEARCH_DIRS = [
    r"D:\Programs\ffmpeg\bin",
    r"C:\ffmpeg\bin",
    r"C:\Program Files\ffmpeg\bin",
    os.path.expanduser(r"~\ffmpeg\bin"),
]


def find_bin(name):
    if name in _BIN_CACHE:
        return _BIN_CACHE[name]
    path = shutil.which(name)
    if not path:
        exe = name + (".exe" if os.name == "nt" else "")
        for d in _SEARCH_DIRS:
            cand = os.path.join(d, exe)
            if os.path.isfile(cand):
                path = cand
                break
    if not path:
        sys.exit(f"[错误] 找不到 {name}，请安装 ffmpeg 或加入 PATH")
    _BIN_CACHE[name] = path
    return path


def ffmpeg():
    return find_bin("ffmpeg")


def ffprobe():
    return find_bin("ffprobe")


def run(cmd, capture=True, quiet=True):
    """执行命令，失败时打印 stderr 并抛出。cmd 为 list。"""
    if not quiet:
        print("$ " + " ".join(str(c) for c in cmd))
    kwargs = {"stdout": subprocess.PIPE if capture else None,
              "stderr": subprocess.PIPE, "text": True, "encoding": "utf-8",
              "errors": "replace"}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    p = subprocess.run(cmd, **kwargs)
    if p.returncode != 0:
        err = (p.stderr or "").strip().splitlines()
        tail = "\n".join(err[-12:]) if err else "(无 stderr)"
        raise RuntimeError(f"命令失败 rc={p.returncode}\n{tail}")
    return p.stdout or ""


def probe_json(path):
    out = run([ffprobe(), "-v", "error", "-print_format", "json",
               "-show_format", "-show_streams", path])
    return json.loads(out)


def fmt_time(sec):
    sec = float(sec)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return f"{h:d}:{m:02d}:{s:06.3f}" if h else f"{m:d}:{s:06.3f}"


def db(x):
    return f"{x:+.1f} dB"


def find_font(name_fragment):
    """在系统字体目录和常见自装字体目录里找字体文件。"""
    dirs = [
        os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"),
        os.path.expanduser(r"~\AppData\Local\Microsoft\Windows\Fonts"),
    ]
    hits = []
    for d in dirs:
        if not os.path.isdir(d):
            continue
        for f in os.listdir(d):
            if f.lower().endswith((".ttf", ".otf", ".ttc")) and \
                    name_fragment.lower() in f.lower():
                hits.append(os.path.join(d, f))
    return hits
