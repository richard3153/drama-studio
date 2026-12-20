import json
d=json.load(open("_p18_shots.json",encoding="utf-8"))
for s in d:
    print(s["idx"], s["shot_size"], "task=",s.get("task"), "beat=",s.get("beat"), "size", s.get("shot_size"))
    vp=s["video_prompt"]
    for kw in ("wide establishing view","spatial layout fully readable","face fills frame","mid-action body mechanics","tight insert","light suction","motion blur","self-illumination"):
        if kw in vp: print("     +", kw)
