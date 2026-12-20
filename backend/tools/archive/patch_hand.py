import io, re
p = r"D:\WFMJ\drama-studio\backend\app\services\script_service.py"
src = io.open(p, encoding="utf-8").read()

specs = [
    ('shot["image_prompt"] = f"{shot[\'image_prompt\']}, {_ct}"',
     '_hd = _hand_seg(shot)      # #323 手性锚：双手镜写死左右手与拇指侧\n{ind}if _hd:\n{ind}    shot["image_prompt"] = f"{{shot[\'image_prompt\']}}, {{_hd}}"'),
    ('_tail_segs.append(_ct_v)',
     '_hd_v = _hand_seg(shot)\n{ind}if _hd_v:\n{ind}    _tail_segs.append(_hd_v)'),
    ('r.image_prompt = f"{r.image_prompt}, {_ct_r}"',
     '_hd_r = _hand_seg(d)\n{ind}if _hd_r:\n{ind}    r.image_prompt = f"{{r.image_prompt}}, {{_hd_r}}"'),
    ('r.video_prompt = f"{r.video_prompt}, {_ct_v2}"',
     '_hd_v2 = _hand_seg(d)\n{ind}if _hd_v2:\n{ind}    r.video_prompt = f"{{r.video_prompt}}, {{_hd_v2}}"'),
]

lines = src.split("\n")
for anchor, code in specs:
    hits = [i for i, l in enumerate(lines) if anchor in l]
    assert len(hits) == 1, (anchor, len(hits))
    i = hits[0]
    ind = re.match(r"[\s]*", lines[i]).group(0)
    lines[i + 1:i + 1] = code.format(ind=ind).split("\n")
io.open(p, "w", encoding="utf-8", newline="\n").write("\n".join(lines))
print("ok")