"""#328 一次性回填：把 P19 已出的 25 条镜头视频按声明的 duration 重新定时。

背景：单帧 i2v 为防跑飞封顶 49 帧（16fps≈3.06s），拆解里 4-5s 的镜只剩 3 秒，
成片按真实长度拼 → 整集变短、台词整体前移。这里用 setpts 等比拉到目标时长
（最多 1.75 倍），与 shot_service 里新接的同名逻辑保持一致。
"""
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from app.config import FFMPEG  # noqa: E402

FFPROBE = FFMPEG.with_name("ffprobe.exe")

DB = Path(__file__).resolve().parent / "data" / "drama_studio.sqlite3"


def dur(p: Path) -> float:
    r = subprocess.run([str(FFPROBE), "-v", "error", "-show_entries",
                        "format=duration", "-of", "csv=p=0", str(p)],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def main(pid_ep=7):
    c = sqlite3.connect(DB)
    rows = list(c.execute(
        "select id, idx, duration, video_path from shots where episode_id=? order by idx",
        (pid_ep,)))
    fixed, skipped = 0, 0
    for sid, idx, want, vp in rows:
        if not vp:
            print(f"s{idx}: 无视频，跳过")
            skipped += 1
            continue
        src = Path(vp)
        if not src.exists():
            print(f"s{idx}: 文件不存在 {src}")
            skipped += 1
            continue
        if src.stem.endswith("_rt"):
            print(f"s{idx}: 已对齐过")
            skipped += 1
            continue
        got = dur(src)
        want = float(want or 0)
        if not want or got <= 0 or (want - got) <= 0.25 or want > got * 1.75:
            print(f"s{idx}: 保持 {got:.2f}s / 目标 {want:.2f}s")
            skipped += 1
            continue
        dst = src.with_name(src.stem + "_rt.mp4")
        r = subprocess.run([str(FFMPEG), "-y", "-v", "error", "-i", str(src),
                            "-filter:v", f"setpts=PTS*{want / got:.6f}",
                            "-r", "16", "-an", "-c:v", "libx264",
                            "-preset", "veryfast", "-crf", "18",
                            "-pix_fmt", "yuv420p", str(dst)],
                           capture_output=True, text=True)
        if r.returncode != 0 or not dst.exists() or dst.stat().st_size <= 1024:
            print(f"s{idx}: 对齐失败 {r.stderr[-200:]}")
            skipped += 1
            continue
        c.execute("update shots set video_path=? where id=?", (str(dst), sid))
        c.commit()
        fixed += 1
        print(f"s{idx}: {got:.2f}s -> {dur(dst):.2f}s 目标 {want:.2f}s")
    print(f"完成：对齐 {fixed}，跳过 {skipped}")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 7)