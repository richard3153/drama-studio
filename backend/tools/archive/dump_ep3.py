import json, urllib.request

d = json.load(urllib.request.urlopen("http://127.0.0.1:8766/api/episodes/3/shots", timeout=30))
rows = d if isinstance(d, list) else d.get("items") or d.get("shots") or []
keys = ["shot_no", "scene_name", "shot_size", "framing_start", "framing_end", "camera_move",
        "camera_dir", "camera_speed", "camera_motivation", "chars", "characters",
        "subject_action", "blocking", "light", "light_baseline", "transition_in",
        "screen_direction", "continuity_guidance", "prev_summary", "next_goal",
        "duration", "props"]
out = []
for r in rows:
    out.append({k: r.get(k) for k in keys})
with open(r"D:\WFMJ\drama-studio\docs\ep3_shots_dump.json", "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=1)
print(len(out))
for o in out:
    print(o["shot_no"], "|", o["shot_size"], "|", o["framing_start"], "->", o["framing_end"],
          "|", o["camera_move"], o["camera_dir"], o["camera_speed"], "|", o["characters"],
          "|", (o["subject_action"] or "")[:40], "|", (o["light"] or "")[:30])