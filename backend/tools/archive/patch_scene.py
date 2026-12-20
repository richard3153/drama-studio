import io, re, sys
p = r"D:\WFMJ\drama-studio\backend\app\services\script_service.py"
src = io.open(p, encoding="utf-8").read()
old = '    "scene": _clean(scene_concept),'
new = ('    # #323：含人物的镜头不许带"空场/无人"词（unoccupied interior space / empty set）。\n'
       '    # 这类词与人形互相抵消，是"人物锁不住"的稳定来源之一。\n'
       '    "scene": (director_pass.strip_empty_set(_clean(scene_concept))\n'
       '              if char_looks else _clean(scene_concept)),')
assert src.count(old) == 2, src.count(old)
src = src.replace(old, new)
io.open(p, "w", encoding="utf-8", newline="\n").write(src)
print("ok")
