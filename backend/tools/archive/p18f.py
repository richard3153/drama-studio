import json
d=json.load(open("_p18_shots.json",encoding="utf-8"))
for s in d[:4]:
    print("="*70)
    for k in ("idx","duration","scene_name","shot_size","camera_move","camera_dir","camera_speed","camera_motivation","framing_start","framing_end","transition_in","light","tod","characters","blocking","action_beats"):
        print(k,":",json.dumps(s.get(k),ensure_ascii=False))
    print("-- video_prompt --")
    print(s.get("video_prompt"))
