import io
p = r"D:\WFMJ\drama-studio\backend\app\services\script_service.py"
src = io.open(p, encoding="utf-8").read()
# 1) 两处 cam_seg 不再走 _en_of 翻译动机（缓存里是别的项目的翻译，会写出 "Chen Mo"）
old_a = '_en_of(shot, "camera_motivation",\n                                            shot.get("camera_motivation", "")),'
new_a = '(shot.get("camera_motivation") or ""),   # #323 原样传中文，由 _camera_motion_seg 换成英文由头'
print("a", src.count(old_a))
src = src.replace(old_a, new_a)
old_b = '_en_of(d, "camera_motivation",\n                                            d.get("camera_motivation") or ""),'
new_b = '(d.get("camera_motivation") or ""),   # #323 同上：不吃翻译缓存（历史上翻成过 Chen Mo）'
print("b", src.count(old_b))
src = src.replace(old_b, new_b)
io.open(p, "w", encoding="utf-8", newline="\n").write(src)
