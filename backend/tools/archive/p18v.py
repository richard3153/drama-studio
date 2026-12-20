import re, io
p="app/services/script_service.py"
s=io.open(p,encoding="utf-8").read()
# 统计 breakdwon 段内 human=bool(char_looks) 出现位置（前 6200 行）
for m in re.finditer(r"human=bool\(char_looks\)", s):
    line = s[:m.start()].count("\n")+1
    print("human=", line)
for m in re.finditer(r'"style_lock": s\["style_lock"\] if char_looks', s):
    print("style_lock", s[:m.start()].count("\n")+1)
for m in re.finditer(r"if char_looks else _clean\(scene_concept\)", s):
    print("scene", s[:m.start()].count("\n")+1)
for m in re.finditer(r"_beauty, bool\(char_looks\)", s):
    print("beauty", s[:m.start()].count("\n")+1)
