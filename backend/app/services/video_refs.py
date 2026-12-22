"""#354 参考素材装配：把「角色三视图 + 场景主图 + 本镜首帧」装成 r2v 的 <Picture N>。

为什么自建而不是装第三方导演台节点：
  官方 `MiniMaxH3ReferenceToVideo` 已经能吃 9 图参考，缺的只是「谁来准备这 9 张图」。
  导演台插件值钱的部分就是这层装配 + 提示词编号，所以这里只补装配，不引入第三方依赖。

顺序是有讲究的（决定 <Picture i> 的编号，也决定模型先看谁）：
  1) 本镜首帧   —— 构图/姿态/景别的硬锚，r2v 没有 first_frame 输入，只能靠第 1 张图当锚；
  2) 出场角色   —— 每角色一张三视图（base_look），没有就退脸锁图，保脸/发型/服装配色；
  3) 场景主图   —— 保住货架/柜台/光源位置，防「换了个便利店」。
总量封顶 8 张：8G 卡的 VAE 编码是逐张过的，参考图越多越慢，且超过 4-5 张后
边际收益基本是零（实测 s15 三张就够了）。
"""
from __future__ import annotations

import json
from pathlib import Path

from ..db import AssetImage, Character, Scene

MAX_REFS = 8


def cast_names(shot) -> list[str]:
    """从 characters_json 取本镜出场角色名（容忍 dict 形态）。"""
    raw = getattr(shot, "characters_json", None) or "[]"
    try:
        data = json.loads(raw) if isinstance(raw, str) else (raw or [])
    except Exception:
        return []
    out: list[str] = []
    for it in data or []:
        if isinstance(it, str):
            name = it.strip()
        elif isinstance(it, dict):
            name = str(it.get("name") or it.get("character") or "").strip()
        else:
            name = ""
        if name and name not in out:
            out.append(name)
    return out


def _latest(db, project_id: int, kind: str, character_id: int | None = None) -> str | None:
    q = db.query(AssetImage).filter(AssetImage.project_id == project_id,
                                     AssetImage.kind == kind)
    if character_id is not None:
        q = q.filter(AssetImage.character_id == character_id)
    row = q.order_by(AssetImage.id.desc()).first()
    return getattr(row, "file_path", None) if row else None


def collect(db, shot, include_frame: bool = True) -> list[dict]:
    """返回 [{path, role, label}]，顺序即 <Picture 1..N> 的编号顺序。"""
    refs: list[dict] = []

    if include_frame:
        fp = getattr(shot, "first_frame_path", None)
        if fp and Path(fp).exists():
            refs.append({"path": str(fp), "role": "frame", "label": "opening frame"})

    pid = int(getattr(shot, "project_id", 0) or 0)
    for name in cast_names(shot):
        ch = (db.query(Character)
              .filter(Character.project_id == pid, Character.name == name)
              .first())
        if not ch:
            continue
        path = _latest(db, pid, "base_look", ch.id) or getattr(ch, "face_lock_path", None)
        if path and Path(path).exists():
            refs.append({"path": str(path), "role": "character", "label": name})

    scene_name = (getattr(shot, "scene_name", "") or "").strip()
    if scene_name:
        sc = (db.query(Scene)
              .filter(Scene.project_id == pid, Scene.name == scene_name)
              .first())
        anchor = getattr(sc, "anchor_path", None) if sc else None
        if not anchor:
            # 场景名对不上时退「最近一张场景主图」，宁可多给一张同项目场景图
            anchor = _latest(db, pid, "scene")
        if anchor and Path(anchor).exists():
            refs.append({"path": str(anchor), "role": "scene", "label": scene_name})

    return refs[:MAX_REFS]


_ROLE_TEXT = {
    "frame": ("this is the opening frame of the shot: begin from exactly this framing, "
              "pose and lighting, then continue the action"),
    "character": ("this is the character sheet of {label}: keep the same face, hairstyle, "
                  "body build and outfit colours for {label}"),
    "scene": ("this is the location plate ({label}): keep the same layout, props, "
              "furniture scale and light sources"),
}


def prompt_prefix(refs: list[dict]) -> str:
    """生成 <Picture N> 编号说明，H3 r2v 要求提示词里用同名标签引用参考图。"""
    parts = []
    for i, r in enumerate(refs, 1):
        tpl = _ROLE_TEXT.get(r.get("role", ""), "")
        text = tpl.format(label=r.get("label", "")) if "{label}" in tpl else tpl
        if text:
            parts.append(f"<Picture {i}> {text}.")
    if not parts:
        return ""
    return " ".join(parts) + " Keep every reference consistent with the shot description below. "


def attach(wf: dict, refs: list[dict], uploaded: list[str]) -> dict:
    """把参考图节点注入 r2v 工作流：wf 里不预置 LoadImage，避免占位文件名校验失败。

    uploaded 与 refs 一一对应（已是 ComfyUI input 目录下的相对文件名）。

    【#354 现场】autogrow 输入在 API 里必须是**嵌套 dict**：`ref_images: {ref_image_0: [节点,0]}`。
    写成扁平 `ref_image_0: [节点,0]` 也能过图校验（动态路径认），但真正执行时会变成
    `execute() got an unexpected keyword argument 'ref_image_0'` —— 校验过了、跑起来才炸。
    """
    if not refs:
        return wf
    box: dict = {}
    for i, (ref, name) in enumerate(zip(refs, uploaded)):
        nid = str(200 + i)
        wf[nid] = {"class_type": "LoadImage", "inputs": {"image": name}}
        box[f"ref_image_{i}"] = [nid, 0]
    wf["104"].setdefault("inputs", {})["ref_images"] = box
    return wf