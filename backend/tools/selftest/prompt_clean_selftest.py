"""提示词去重 + 无进度看门狗自测（2026-12-05）。

跑法：cd backend; .venv\\Scripts\\python.exe _prompt_clean_selftest.py
"""
from app.services.prompt_clean import (clean_image_prompt, clean_video_prompt,
                                       dedupe_prompt)
from app.adapters.comfyui_adapter import _stall_exceeded

FAIL = []
def ck(cond, msg, extra=""):
    print(("  ✅ " if cond else "  ❌ ") + msg + (f"  {extra}" if extra and not cond else ""))
    if not cond:
        FAIL.append(msg)

print("1) 精确重复段只留一次")
s = "dolly in, soft light, dolly in, soft light, wide shot"
ck(dedupe_prompt(s) == "dolly in, soft light, wide shot", "重复段去重", dedupe_prompt(s))

print("2) 已被前文包含的长段丢弃（style_lock vs vocab style 组）")
s = ("cinematic film still, movie-grade lighting, teal-orange color grading, dramatic rim light, "
     "cinematic film still, shallow depth of field, teal-orange color grading, ICU ward")
out = dedupe_prompt(s)
ck(out.lower().count("cinematic film still") == 1, "cinematic film still 只剩 1 次", out)
ck(out.lower().count("teal-orange color grading") == 1, "teal-orange 只剩 1 次", out)
ck("ICU ward" in out, "中文/实义内容保留")

print("3) 短词不被子串规则吃掉")
s = "whip-fast pan, handheld fast drift, fast"
ck(dedupe_prompt(s) == s, "短词 fas​t 保留", dedupe_prompt(s))

print("4) 顺序与大小写不变")
s = "A b, C d"
ck(dedupe_prompt(s) == "A b, C d", "原样返回")

print("5) 空值安全")
ck(dedupe_prompt("") == "" and dedupe_prompt(None) == "", "空串/None 不抛")
ck(clean_video_prompt("  a ,, b ,").startswith("a, b"), "空段与悬空逗号被清理",
   clean_video_prompt("  a ,, b ,"))
ck(clean_video_prompt("a, b").count("no fade to black") == 1, "视频补不切/不黑约束")
ck(clean_video_prompt(clean_video_prompt("a, b")) == clean_video_prompt("a, b"),
   "收尾约束不重复叠加")

print("5b) 视频专用剥离（别镜摘要 / blocking / 静帧词）")
_s = ("cinematic film still, medium shot, action beats: two men walk in, "
      "blocking: doctor standing, nurse looking angry, door opening slowly, "
      "character movement: door opens, continuous scene from the previous shot "
      "(doctor forces wide grin, eyes glow faintly with unnatural), "
      "same location, match cut from previous shot, 4s take")
_o = clean_video_prompt(_s)
ck("doctor" not in _o, "blocking 里的镜外角色被剥掉", _o)
ck("eyes glow" not in _o, "上一镜摘要括号被整段剥掉", _o)
ck("film still" not in _o and "cinematic shot" in _o, "静帧词换成 cinematic shot", _o)
ck("match cut" not in _o, "match cut 段被剥掉", _o)
ck("same location" in _o and "door opens" in _o, "本镜内容与调度保留", _o)

print("5c) i2v 有首帧时剥静态构图/时段 + 运镜软化")
_s2 = ("cinematic shot, hospital room, urban night, foreground:bed with monitors;"
       "midground:nurse standing;background:window showing city lights, "
       "action beats: two men walk in, camera: handheld follow with subtle drift to the left fast, "
       "framed as medium shot")
_o2 = clean_video_prompt(_s2, has_first_frame=True)
ck("foreground:" not in _o2 and "background:" not in _o2, "三层构图被剥掉（画面由首帧给定）", _o2)
ck("urban night" not in _o2, "时段词被剥掉", _o2)
ck("fast" not in _o2 and "steady" in _o2, "camera 段快运镜软化", _o2)
ck("action beats" in _o2 and "two men walk in" in _o2, "动作 beats 保留", _o2)
ck("hospital room" in _o2, "场景实体词保留", _o2)
ck(clean_video_prompt(_s2).count("foreground:") == 1, "无首帧时不动构图描述（图生图前）")

print("6) 长度上限按逗号边界截断")
long = ", ".join(["segment number %02d padded with words" % i for i in range(40)])
cut = clean_video_prompt(long, max_len=200)
ck(len(cut) <= 200 and not cut.endswith(","), "截到 200 内且不切半句", str(len(cut)))
ck(cut.split(",")[-1].strip().startswith("segment number"), "最后一段是完整段")

print("7) 图片提示词同规则")
ck(clean_image_prompt("anime screencap, cel shading, anime screencap") ==
   "anime screencap, cel shading", "图prompt去重")

print("8) 真实样本（ep1 s10，库里有就校验）")
try:
    from app.db import SessionLocal, Shot
    with SessionLocal() as db:
        row = db.query(Shot).filter(Shot.episode_id == 1, Shot.idx == 10).first()
    if row and row.video_prompt:
        raw = row.video_prompt
        out = clean_video_prompt(raw)
        ck(len(out) <= len(raw), f"不增长 {len(raw)}→{len(out)}")
        ck(clean_video_prompt(out) == out, "幂等（已清洗的再洗一次不变）")
        ck(out.lower().count("cinematic film still") == 0, "样本文本静帧词清零")
        ck("doctor" not in out.lower(), "样本里镜外的 doctor 已清零")
        ck(len(out) > 800, "没有把内容误删到不成句", str(len(out)))
    else:
        print("  ⚠️ 样本不存在，跳过")
except Exception as e:
    print("  ⚠️ 跳过（无数据库）：", e)

print("9) 无进度看门狗")
ck(_stall_exceeded(True, 46 * 60, 45) is True, "ws 活着且超时 → 判死")
ck(_stall_exceeded(True, 44 * 60, 45) is False, "未超时 → 继续等")
ck(_stall_exceeded(False, 999 * 60, 45) is False, "ws 断开 → 不判死（防误杀）")
ck(_stall_exceeded(True, 999 * 60, 0) is False, "stall=0 → 关闭看门狗")

print()
print("ALL OK" if not FAIL else f"FAILED: {FAIL}")
raise SystemExit(0 if not FAIL else 1)