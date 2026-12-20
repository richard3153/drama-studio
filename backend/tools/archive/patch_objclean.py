import io, re
p = r"D:\WFMJ\drama-studio\backend\app\services\script_service.py"
src = io.open(p, encoding="utf-8").read()

a_old = '    if _tail_segs:\n        shot["video_prompt"] = f"{shot[\'video_prompt\']}, {\', \'.join(_tail_segs)}"'
a_new = a_old + ('\n    if not (shot.get("characters") or []):\n'
                 '        # #323 空镜去人物词（视频层）：空景里带着 "face fills the frame" 就会长出人脸\n'
                 '        shot["video_prompt"] = director_pass.strip_human_tokens(shot["video_prompt"])')
assert src.count(a_old) == 1, src.count(a_old)

b_old = '    _hd_v2 = _hand_seg(d)'
b_new = ('    if not (d.get("characters") or []):\n'
         '        r.video_prompt = director_pass.strip_human_tokens(r.video_prompt)\n'
         '    _hd_v2 = _hand_seg(d)')
assert src.count(b_old) == 1, src.count(b_old)

src = src.replace(a_old, a_new).replace(b_old, b_new)
io.open(p, "w", encoding="utf-8", newline="\n").write(src)
print("ok")
