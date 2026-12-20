# s7/s17 定点补强：工具主语被空镜模板吃掉（s7 丢了铁锹）、s17 动作不够具体
import sqlite3, json

c = sqlite3.connect(r"data\drama_studio.sqlite3")
c.row_factory = sqlite3.Row

# s7：卡片动作是「铁锹挖出半截发黑白骨」，但空镜模板把工具主语丢了，
# 只剩 "half-bone emerges from earth"，于是画成洞穴里一根静物白骨。
s7 = c.execute("select id,image_prompt from shots where episode_id=5 and idx=7").fetchone()
p = s7["image_prompt"]
p = p.replace("half-bone emerges from earth",
              "a rusted iron spade blade bites into the packed earth, dry soil crumbling away, "
              "a half-buried blackened white bone emerging from the soil, clods of dirt and dust in the air")
p = p.replace("detail shot of the empty space, no people, the place itself is the subject",
              "tight detail shot, no people, spade and bone fill the frame")
c.execute("update shots set image_prompt=? where id=?", (p, s7["id"]))
print("s7 ->", p)

# s17：卡片是「青铜灯震动，陈九斤脚滑跌入流沙」，画面只画了站在石棺前的人。
s17 = c.execute("select id,image_prompt from shots where episode_id=5 and idx=17").fetchone()
p2 = s17["image_prompt"]
p2 = p2.replace("Chen Jiujin slips into quicksand, he reacts with a visible startle, weight shifting back",
                "Chen Jiujin's boots break through the crust, his left leg sinking knee-deep into wet quicksand, "
                "sand sliding and collapsing under him, body thrown off balance leaning backward, "
                "arms flung out to catch himself, panic on his face, the bronze lantern beside him tilted and shaking")
c.execute("update shots set image_prompt=? where id=?", (p2, s17["id"]))
print("s17 ->", p2[:600])
c.commit()
c.close()