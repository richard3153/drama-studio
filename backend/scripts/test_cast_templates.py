"""角色原型库的纯函数体检（不碰数据库、不出图、零成本）。

跑法：backend\.venv\Scripts\python.exe scripts\test_cast_templates.py
判据：
 1. 18 个原型齐、每个都有 face/hair/makeup/clothing；
 2. face 里必须带骨相锚词（cheekbone/jawline/nose bridge…），否则"还是平均脸"；
 3. 命中：霸总/白月光/恶毒女配/仙尊/小师妹/萌宝 等典型人设别名要能对上；
 4. 只补空：已有具体服装/发型不得被原型覆盖；
 5. 平均脸要升级、已设计过的脸不重复累加；
 6. 非人角色（水鬼）不套人类原型。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import cast_templates as ct  # noqa: E402

fails = []


def check(name, cond, extra=""):
    print(("  OK   " if cond else "  FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))
    if not cond:
        fails.append(name)


print("① 原型完整性")
check("原型数量=18", len(ct.TEMPLATES) == 18, len(ct.TEMPLATES))
check("key 唯一", len({t["key"] for t in ct.TEMPLATES}) == len(ct.TEMPLATES))
for t in ct.TEMPLATES:
    for k in ("face", "hair", "makeup", "clothing"):
        check(f"{t['key']}.{k} 非空", bool(str(t["slots"].get(k) or "").strip()))

print("② 每个原型 face 都带骨相锚词")
for t in ct.TEMPLATES:
    low = t["slots"]["face"].lower()
    check(f"{t['key']} 有骨相", any(a in low for a in ct._FACE_ANCHORS), t["slots"]["face"][:60])
    check(f"{t['key']} 词数<=14", len(t["slots"]["face"].split(",")) <= 14)

print("③ 别名命中")
cases = [
    ("顾总，三十八岁，集团董事长", "male", "ba_zong"),
    ("贺庭洲，京圈太子爷", "male", "jie_ao_tai_zi"),
    ("苏晚，白月光，男主初恋", "female", "bai_yue_guang"),
    ("林薇薇，恶毒女配，绿茶", "female", "e_du_nv_pei"),
    ("沈砚，青云宗仙尊", "male", "xian_zun"),
    ("小师妹，青云宗", "female", "xiao_shi_mei"),
    ("五岁萌宝", "child", "meng_bao"),
    ("太后娘娘", "female", "tai_hou"),
]
for text, sex, want in cases:
    got = ct.match(text, {"identity": sex})
    check(f"『{text}』→{want}", got is not None and got["key"] == want,
          got["key"] if got else "None")

print("④ 只补空、不覆盖已有具体设定")
slots = {"identity": "male, late thirties, chairman of a conglomerate",
         "clothing": "washed-out brown linen robe, straw sandals",
         "hair": "shaved head, three ordination scars"}
out, key = ct.harmonize(slots, "顾总，集团董事长")
check("命中原型", key == "ba_zong", key)
check("已有服装不被覆盖", out["clothing"] == slots["clothing"], out["clothing"])
check("已有发型不被覆盖", out["hair"] == slots["hair"], out["hair"])
check("空槽被补齐(face)", "cheekbone" in out["face"].lower(), out.get("face", ""))
check("空槽被补齐(makeup)", bool(out.get("makeup")), out.get("makeup", ""))

print("⑤ 平均脸升级 / 已设计的脸不累加")
plain = {"identity": "female, twenties, heiress",
         "face": "oval face, black eyes, straight nose"}
out2, k2 = ct.harmonize(plain, "苏晚，白月光")
check("平均脸被升级", "cheekbone" in out2["face"].lower() or "jawline" in out2["face"].lower(),
      out2["face"])
rich = {"identity": "female, twenties, heiress",
        "face": ("narrow oval face, soft high cheekbones, defined jawline, "
                 "phoenix eyes, straight nose bridge, tiny mole under right eye")}
out3, _ = ct.harmonize(rich, "苏晚，白月光")
check("已设计的脸原样保留", out3["face"] == rich["face"], out3["face"])

print("⑥ 记忆点保留")
mem = {"identity": "female, twenties", "face": "oval face, black eyes, small scar on chin"}
out4, _ = ct.harmonize(mem, "苏晚，白月光")
check("原疤被保留", "scar on chin" in out4["face"].lower(), out4["face"])

print("⑦ 非人角色不套人类原型")
ghost = {"identity": "female, water ghost, long wet hair over face",
         "face": "gaunt pale face, black water stains"}
out5, k5 = ct.harmonize(ghost, "水鬼")
check("水鬼跳过原型", k5 == "" and out5["face"] == ghost["face"], k5)

print("⑧ 无别名角色走结构基线（P45 现场原样复现）")
shen = {"identity": "male, mid thirties, wandering sword repairer",
        "face": "oval face, sharp features, faint scar on cheek",
        "clothing": "worn dark blue robe"}
out6, k6 = ct.harmonize(shen, "沈砚 归墟海畔的修剑人，长袍")
check("命中古装男基线", k6 == "baseline_male_ancient", k6)
check("基线补了骨相", "cheekbone" in out6["face"].lower(), out6["face"])
check("基线没动服装", out6["clothing"] == shen["clothing"], out6["clothing"])
check("疤被保留", "scar on cheek" in out6["face"].lower(), out6["face"])
elder = {"identity": "male, late sixties, ferryman grandfather",
         "face": "angular face, deep-set eyes, subtle lines of age"}
out7, k7 = ct.harmonize(elder, "沈鹤年 老船夫 古装")
check("长辈年龄痕迹被保留", "lines of age" in out7["face"].lower(), out7["face"])
stale = {"identity": "male, young adult, sword repairer",
         "face": "oval face, sharp features, faint scar on cheek",
         "face_visual": "medium narrow eyes, square jaw face, narrow mouth"}
out9, _ = ct.harmonize(stale, "沈砚 修剑人 古装")
check("换脸后旧的反读 face_visual 被清掉", "face_visual" not in out9, out9.get("face_visual"))
noinfo = {"identity": "", "face": ""}
out8, k8 = ct.harmonize(noinfo, "")
check("判不出性别时不动", k8 == "" and out8.get("face", "") == "", k8)
check("allow_baseline=False 时不兜底",
      ct.harmonize(shen, "沈砚", allow_baseline=False)[1] == "")

print("⑨ 提示词与负向")
g = ct.guide_line()
check("guide 含骨相要求", "骨相" in g and "平均脸" in g)
check("guide 列出原型中文名", "仙尊" in g and "白月光" in g)
neg = ct.negative_extra()
check("负向挡网红脸", "influencer" in neg and "no bone structure" in neg)

print("⑩ 别名只看「名字+描述」窗口，不被剧本正文带偏")
# 2026-12-30 沈鹤年现场：evidence = 描述 + 整集剧本，正文里"转向师父沈鹤年"的
# 「师父」把他判成了仙尊，凭空补了 white jade crown / silver hairpin
boatman = {"identity": "male, middle aged, master/elder", "ethnicity": "chinese",
           "appearance": "tall, slender build, late 40s",
           "face": "angular face, deep-set eyes, subtle lines of age",
           "hair": "long, dark hair tied back",
           "clothing": "deep indigo flowing robe, dark trousers, simple dark sandals",
           "expression": "calm steady gaze", "pose": "standing straight, arms relaxed at sides",
           "palette": "indigo, black"}
desc = "male, middle aged, master/elder，tall, slender build, late 40s，long, dark hair tied back，de"
script = "△ 沈砚的目光从剑上移开，转向师父沈鹤年。\n沈鹤年:(平静) 砚儿，你撑住了。"
out10, k10 = ct.harmonize(dict(boatman), desc + " " + script)
check("剧本里的「师父」不再把人判成仙尊", k10 == "baseline_male_ancient", k10)
check("不再凭空补玉冠银簪", not out10.get("accessories"), out10.get("accessories"))
check("长袍仍是自己的", out10["clothing"] == boatman["clothing"], out10["clothing"])
check("名字+描述里的人设词仍然命中",
      ct.harmonize({}, "小美，典型白月光")[1] == "bai_yue_guang")
out11, k11 = ct.harmonize({}, "沈鹤年 修仙门派的长老，白衣胜雪")
check("空白角色仍吃整套原型（含配饰）",
      k11 == "xian_zun" and out11.get("accessories") == "white jade crown, silver hairpin", k11)

print("\n结果：" + ("全部通过" if not fails else f"{len(fails)} 项失败 → {fails}"))
sys.exit(1 if fails else 0)
