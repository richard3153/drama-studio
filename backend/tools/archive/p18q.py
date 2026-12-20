import json, urllib.request
d=json.load(urllib.request.urlopen("http://127.0.0.1:8766/api/episodes/5/shots", timeout=60))
print("N", len(d))
for s in d[:3]:
    print("="*60, s["idx"], s["shot_size"])
    print("IMG:", s["image_prompt"][:600])
    print("VID:", s["video_prompt"][:700])
