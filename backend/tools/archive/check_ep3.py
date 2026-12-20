import json, urllib.request, io

d = json.load(urllib.request.urlopen("http://127.0.0.1:8766/api/episodes/3/shots", timeout=30))
rows = d if isinstance(d, list) else d.get("items") or d.get("shots") or []
pick = {1, 3, 6, 11, 13, 16}
out = {}
print("=== 运镜/转场/光 ===")
for r in rows:
    print(f'S{r.get("idx"):>2} {r.get("shot_size"):>3} {r.get("camera_move"):>3} '
          f'{r.get("framing_start") or "-"}->{r.get("framing_end") or "(hold)"} '
          f'trans={r.get("transition_in") or "-"} light={(r.get("light") or "")[:26]}')
    if r.get("idx") in pick:
        out[r["idx"]] = r
print()
for i, r in sorted(out.items()):
    print(f"===== S{i} image_prompt =====")
    print(r.get("image_prompt") or "")
    print(f"----- S{i} video_prompt -----")
    print((r.get("video_prompt") or "")[:1400])
    print()
json.dump(out, io.open(r"D:\WFMJ\drama-studio\docs\ep3_fix_shots.json", "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)