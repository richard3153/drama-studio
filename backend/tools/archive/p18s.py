import json, urllib.request, re
d=json.load(urllib.request.urlopen("http://127.0.0.1:8766/api/episodes/5/shots", timeout=60))
pats=["fluorescent","neon","LED","monitor","phone","CCTV","car ","elevator","office","subway","air conditioner","evidence bag","police tape","wide establishing view","face fills frame","spatial layout"]
for s in d:
    vp=s["video_prompt"]; ip=s["image_prompt"]
    hits=[p for p in pats if p.lower() in (vp+ip).lower()]
    cn = len(re.findall(r"[\u4e00-\u9fa5]", vp))
    print(s["idx"], s["shot_size"], "| cn_chars_in_vp:", cn, "| hits:", hits)
