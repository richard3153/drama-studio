import io
p = r"D:\WFMJ\drama-studio\backend\app\services\script_service.py"
src = io.open(p, encoding="utf-8").read()
b_old = '    _hd_v2 = _hand_seg(d)'
b_new = ('    if not (d.get("characters") or []):\n'
         '        r.video_prompt = director_pass.strip_human_tokens(r.video_prompt)\n'
         '    _hd_v2 = _hand_seg(d)')
print("count", src.count(b_old))
if src.count(b_old) == 1 and 'strip_human_tokens(r.video_prompt)' not in src:
    src = src.replace(b_old, b_new)
    io.open(p, "w", encoding="utf-8", newline="\n").write(src)
    print("patched")
