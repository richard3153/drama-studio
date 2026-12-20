import io
p="app/services/script_service.py"
lines=io.open(p,encoding="utf-8").read().split("\n")
out=[]
changed=[]
seen_filter=0
for i,l in enumerate(lines,1):
    src=l
    if "human=bool(char_looks)" in l:
        l=l.replace("human=bool(char_looks)","human=_has_cast")
    if '"style_lock": s["style_lock"] if char_looks' in l:
        l=l.replace('"style_lock": s["style_lock"] if char_looks',
                    '"style_lock": s["style_lock"] if _has_cast')
    if "if char_looks else _clean(scene_concept)" in l:
        l=l.replace("if char_looks else _clean(scene_concept)",
                    "if _has_cast else _clean(scene_concept)")
    if "_beauty, bool(char_looks)" in l:
        l=l.replace("_beauty, bool(char_looks)","_beauty, _has_cast")
    if l!=src:
        changed.append((i,src.strip()[:70],"->",l.strip()[:70]))
    out.append(l)
    # rebuild 路径：第二处 "char_looks = [x for x in char_looks if x]" 后补 _has_cast
    if "char_looks = [x for x in char_looks if x]" in l:
        seen_filter+=1
        if seen_filter==2:
            out.append("        _has_cast = bool(d[\"characters\"])   # #325 有人与否看 characters，不看外观槽")
            changed.append((i,"INSERT _has_cast","",""))
io.open(p,"w",encoding="utf-8").write("\n".join(out))
for c in changed: print(*c)
