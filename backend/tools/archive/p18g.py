import json
d=json.load(open("_p18_shots.json",encoding="utf-8"))
for s in d:
    print(s["idx"], s["scene_name"], s["shot_size"], s["camera_move"], "| tr", s["transition_in"], "| chars", s["characters"], "| props", s.get("props"), "| frame_start", s.get("framing_start"), "end", s.get("framing_end"), "| len", len(s["video_prompt"]))
    for b in s["action_beats"]:
        print("    ", b.get("phase"), "|", b.get("text"))
