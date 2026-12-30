"""生成"近景空镜底板"：把海畔场景拍成近景机位（无人），供近景人物镜当 init。

    .venv\\Scripts\\python.exe scripts\\gen_closeup_plate.py 45 13
    .venv\\Scripts\\python.exe scripts\\gen_closeup_plate.py 45 13 --tall

## 为什么要有这张图（用户拍板的 A 方案）

P45 ep1 的 s2/s16 是"单人近景 + 要海畔环境"，两个通道都不成立：

- 场景弱锚（全景场景板当 init）→ 构图被全景锁死，人永远被画成"站在海边的小全身"；
- 定妆正脸锚 → 画幅立刻收到近景，但棚拍灰底与粗布衣一起带进来，海边没了。

A 方案把"构图"和"环境"拆成两张图：先按近景机位拍一张**没人的海畔空镜**，
再用它当 init（denoise 0.62）把人物画进去——构图由这张空镜决定，环境本身就是海畔。

产物：`data/projects/<pid>/assets/p<pid>_scene<sid>_closeup.png`（9:16 竖版）。
`shot_service._scene_closeup_image()` 会自动找它并给单人近景/特写镜用。
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.adapters.comfyui_adapter import ComfyUIAdapter  # noqa: E402
from app.db import Scene, SessionLocal  # noqa: E402
from app.services import shot_service as S  # noqa: E402

#: 近景机位的空镜描述（无人；背景只留"能认出是这个地方"的信息）
#:
#: 构图要点（第一版踩过的坑）：底板不能拍成"风景照"。第一版是低机位仰视灯塔柱，
#: 画面被柱子和湿石填满、中间没有立足位，denoise 0.62 时模型**完全不画人**（出图是纯空镜）。
#: 这一版改成平视中景：**中上三分之二是海与夜空，中间与下缘留出干净空间**，
#: 让人物有地方站、有背景可衬。
_CLOSE_TMPL = (
    "cinematic film still, 35mm film photography, natural texture, "
    "medium shot at eye level looking out over the sea, camera at the height of a "
    "standing person's chest, an empty clear area in the centre and lower third of the "
    "frame where a person would stand, wet dark rock ledge along the bottom edge only, "
    "no person, no figure, no human silhouette anywhere in the frame, "
    "{env}, the sea and the night sky fill the upper two thirds, "
    "shallow depth of field, the far background falls into soft bokeh, "
    "night, moonlight as the single key light, cool tone, high contrast, "
    "wet surfaces catching a faint sheen, sea spray in the air near the lens, "
    "no text, no letters, no watermark"
)
_NEG = ("person, people, human, figure, silhouette, face, hands, crowd, character, "
        "text, letters, watermark, logo, cartoon, illustration, oversaturated")


async def main() -> None:
    pid, sid = int(sys.argv[1]), int(sys.argv[2])
    db = SessionLocal()
    sc = db.query(Scene).filter(Scene.id == sid).first()
    if not sc:
        print("场景不存在")
        return
    pj = db.query(S.Project).filter(S.Project.id == pid).first()
    print("场景:", sc.name, "| 项目:", pj.name)

    env = ""
    try:
        import json
        pj_j = json.loads(sc.prompt_json or "{}")
        env = ", ".join(x for x in (pj_j.get("space"), pj_j.get("elements")) if x)
    except Exception:
        pass
    if not env:
        env = str(sc.description or sc.name)

    prompt = _CLOSE_TMPL.format(env=env)
    qw, qh = (832, 1216) if "--tall" in sys.argv else (768, 1344)
    save_root = Path("data") / "projects" / str(pid) / "assets"
    save_root.mkdir(parents=True, exist_ok=True)
    out_name = f"p{pid}_scene{sid}_closeup"

    comfy = ComfyUIAdapter()
    model_key, model = await S.pick_model("scene", "high", model_key="img_qwen_image")
    print("底模:", model_key, model.get("weight"))
    print("正向:", prompt[:160], "...")
    out = await S._qwen_t2i(comfy, model, prompt, _NEG, [], qw, qh, 20261230,
                            save_root, f"closeup_{pid}_{sid}")
    dst = save_root / f"{out_name}.png"
    if Path(out).resolve() != dst.resolve():
        import shutil
        shutil.copyfile(out, dst)
    print("→", dst)


if __name__ == "__main__":
    asyncio.run(main())
