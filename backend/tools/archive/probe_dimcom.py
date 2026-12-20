import sys
sys.path.insert(0, r"D:\WFMJ\drama-studio\backend")
from app.services import real_scale as rs

for s in ["她坐在扶手椅上，手里捏着一枚铜钱",
          "头顶的吊灯晃了一下",
          "墙角立着一只斗柜",
          "他把脚凳挪到窗边",
          "洗手间的小便器"]:
    hit = rs.lookup(s, "object")
    print("-", s)
    print("   hit:", (hit.zh[0], hit.lo, hit.hi) if hit else None)
    print("   clause:", rs.object_clause(s)[:150])