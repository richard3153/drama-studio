import io, re
p = r"D:\WFMJ\drama-studio\backend\app\services\script_service.py"
lines = io.open(p, encoding="utf-8").read().split("\n")
fixed = 0
for i, l in enumerate(lines):
    if re.match(r"^_hd(_v|_r|_v2)? = _hand_seg\(", l):
        # 下一行 if _hd 的缩进就是本行该有的缩进
        nxt = lines[i + 1]
        ind = re.match(r"[\s]*", nxt).group(0)
        lines[i] = ind + l
        fixed += 1
io.open(p, "w", encoding="utf-8", newline="\n").write("\n".join(lines))
print("fixed", fixed)
