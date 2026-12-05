"""存量提示词清污（2026-12-05）：每镜只留 1 条题材 hooks + 去重。

背景：`combined_shot_vocab` 原来把题材的 4 条"名场面钩子"全量塞进每一镜，
一个 ICU 病房的进人镜头同时被要求出现"浮空系统面板 / 升级金光 / 空中背包卡片 /
倒计时全息"——四个互不相干的东西挤一帧，画面必然错戏。
代码侧已改为"每镜 1 条、按镜号轮换"，本脚本负责把**已经落库的旧提示词**洗一遍。

用法：
  .venv\\Scripts\\python.exe _clean_prompt_migration.py            # 只预览
  .venv\\Scripts\\python.exe _clean_prompt_migration.py --apply     # 写库（先备份）
"""
import json
import sys
from pathlib import Path

from app.db import SessionLocal, Shot, Project
from app.services.prompt_clean import clean_video_prompt, clean_image_prompt, hook_policy
from app.style_vocab import GENRE_VOCAB

APPLY = "--apply" in sys.argv
import time
BACKUP = Path(f"data/prompt_clean_backup_{time.strftime('%Y%m%d_%H%M%S')}.json")


def strip_extra_hooks(prompt: str, genre: str, idx: int,
                      vfx_type: str = "") -> tuple[str, list[str]]:
    """按 hook_policy 只留应留的钩子：写实镜全摘，特效镜只留与特效同名那条。"""
    pack = GENRE_VOCAB.get((genre or "").strip()) or {}
    hooks = [h for h in pack.get("hooks", []) if h]
    if not hooks or not prompt:
        return prompt, []
    max_n, hint = hook_policy(vfx_type)
    if max_n <= 0:
        keep = None
        # 写实镜（无特效）：题材层整层不注入，mood 也一起摘
        # （"cyan-magenta system glow / semi-transparent UI reflections" 出现在 ICU 病房同样是错戏）
        hooks = hooks + [m for m in pack.get("mood", []) if m]
    elif hint:
        match = [h for h in hooks if hint.lower() in h.lower()]
        keep = match[0] if match else None
    else:
        keep = hooks[idx % len(hooks)]
    low = prompt.lower()
    present = [h for h in hooks if h.lower() in low]
    dropped = []
    out = prompt
    for h in present:
        if h == keep:
            continue
        for pat in (f", {h}", f"{h}, ", h):
            if pat in out:
                out = out.replace(pat, "", 1)
                dropped.append(h)
                break
    if dropped:
        out = clean_video_prompt(out)
    return out, dropped


def main():
    backup = {}
    changed = 0
    with SessionLocal() as db:
        for shot in db.query(Shot).order_by(Shot.idx).all():
            proj = db.get(Project, shot.project_id)
            genre = getattr(proj, "genre", "") or ""
            new_v, drop_v = strip_extra_hooks(shot.video_prompt or "", genre, shot.idx, shot.vfx_type or "")
            new_i, drop_i = strip_extra_hooks(shot.image_prompt or "", genre, shot.idx, shot.vfx_type or "")
            new_v = clean_video_prompt(new_v)
            new_i = clean_image_prompt(new_i)
            if new_v == (shot.video_prompt or "") and new_i == (shot.image_prompt or ""):
                continue
            changed += 1
            print(f"ep{shot.episode_id} s{shot.idx}: video {len(shot.video_prompt or '')}→{len(new_v)}"
                  f"{' 摘钩子' + str(len(drop_v)) if drop_v else ''}"
                  f" | image {len(shot.image_prompt or '')}→{len(new_i)}"
                  f"{' 摘钩子' + str(len(drop_i)) if drop_i else ''}")
            if drop_v:
                print("    摘掉:", "; ".join(drop_v))
            if APPLY:
                backup.setdefault("shots", {})[str(shot.id)] = {
                    "idx": shot.idx, "episode_id": shot.episode_id,
                    "video_prompt": shot.video_prompt, "image_prompt": shot.image_prompt}
                shot.video_prompt = new_v
                shot.image_prompt = new_i
        if APPLY:
            db.commit()
    print(f"\n{'已写库' if APPLY else '预览模式'}：{changed} 个镜头需要清洗")
    if APPLY and backup:
        BACKUP.parent.mkdir(parents=True, exist_ok=True)
        BACKUP.write_text(json.dumps(backup, ensure_ascii=False, indent=1), encoding="utf-8")
        print("原值备份 ->", BACKUP)


main()