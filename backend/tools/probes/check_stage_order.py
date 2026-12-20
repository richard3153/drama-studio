import glob
import os

f = max(glob.glob(r"D:\WFMJ\drama-studio\frontend\dist\assets\index-*.js"), key=os.path.getmtime)
s = open(f, encoding="utf-8").read()
out = []
for k in ("projects", "script", "assets", "storyboard", "canvas", "voice", "edit", "export"):
    out.append((k, s.find('key:"' + k + '"')))
print(os.path.basename(f), out)
print("顺序 OK" if [x[1] for x in out] == sorted(x[1] for x in out) and all(v > 0 for _, v in out) else "顺序不对/未命中")