"""#411 改拍法：把"双人 + 全身体位"压不住的四个镜头换成能拍成的拍法。

    .venv\\Scripts\\python.exe scripts\\recast_shots_411.py 65 --dry
    .venv\\Scripts\\python.exe scripts\\recast_shots_411.py 65
    .venv\\Scripts\\python.exe scripts\\recast_shots_411.py 65 --restore

## 为什么改拍法而不是继续修提示词

P45 ep1 这四镜连出 3–4 版，失败形态稳定不变：

- s2（近景 reaction，单人）：永远画成"中景偏全身、表情平静"；
- s16（中景 action，师徒两人）：永远两人各持一把断剑、并排全身、看向镜头；
- s21（全景 establish，一人跪一人站）：要么两人并排站着，要么只画一个人、人占画高 78%；
- s23（中景 reveal，两人 + 断剑插礁石）：剑永远在手里，两人并排对峙。

共同点：卡要求的是**两个人 + 真实的全身高低差（俯身/跪/倾倒）**。8G 卡上的
Qwen 在竖版里遇到"两个人 + 全身"只会摊成并排站姿——这不是提示词措辞能改的，
是构图本身的容量问题。所以按图 02 的口径（正反打/过肩/特写交替）改拍法：

| 镜 | 原拍法 | 新拍法 | 只锁几张脸 |
|---|---|---|---|
| s2 | 近景单人（卡里同时带轴位与道具） | 近景单人 + 硬收口（画幅切胸口） | 1 |
| s16 | 中景双人全身 | **过肩**：沈砚后脑右肩前景虚化 + 沈鹤年侧脸 | 1（只锁沈鹤年） |
| s21 | 全景双人（一人跪一人站） | **俯拍单人**：沈砚跪地仰视，画面上缘只留沈鹤年衣摆/影子 | 1（只锁沈砚） |
| s23 | 中景双人 + 断剑插礁石 | **物件特写**：断剑斜插礁石，人退到画外（只有脱手动作） | 0 |

剧情、台词、时长、镜号一律不动；只改 shot_size / camera_angle / composition /
subject_action / characters_json。旧值快照在 `data/ep65_recast_before.json`，
`--restore` 可一键回滚。
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "data", "drama_studio.sqlite3")
COLS = ("shot_size", "camera_angle", "camera_move", "composition",
        "subject_action", "characters_json", "props_json")

#: idx → 新拍法（中文，与库内其他字段同一种写法；装配时会统一翻成英文）
NEW = {
    2: {
        "shot_size": "近景",
        "camera_angle": "平视",
        "composition": "单人近景，画面切在胸口以上，人物居中略偏左，背景灯塔与礁石虚化",
        "subject_action": "沈砚眉头骤紧，眼睛睁大，嘴唇微张，下颌绷紧",
        "characters_json": json.dumps(["沈砚"], ensure_ascii=False),
        "props_json": "[]",
    },
    16: {
        # 过肩：沈砚只留后脑与右肩（无脸），沈鹤年的侧脸与低垂的视线是主体
        "shot_size": "中近景",
        "camera_angle": "过肩",
        "composition": "过肩镜头：沈砚的后脑与右肩在前景左侧虚化占三分之一，"
                       "沈鹤年侧脸在中景偏右，浅景深，背景海面虚化",
        "subject_action": "沈鹤年俯身，眉头拧紧，视线下压钉在下方断剑上",
        "characters_json": json.dumps(["沈鹤年"], ensure_ascii=False),
        "props_json": json.dumps(["断剑"], ensure_ascii=False),
    },
    21: {
        # 俯拍单人：跪姿由俯角交代，站着的那位只留一截衣摆与影子
        "shot_size": "全景",
        "camera_angle": "俯拍",
        "composition": "俯拍单人：沈砚跪在礁石上占画面中下部，环境占三分之二，"
                       "画面上缘只留沈鹤年的一截衣摆与影子",
        "subject_action": "沈砚双膝着地跪在礁石旁，上身挺直，仰头看向画面上方",
        "characters_json": json.dumps(["沈砚"], ensure_ascii=False),
        "props_json": json.dumps(["断剑"], ensure_ascii=False),
    },
    23: {
        # 物件特写：断剑是主体，人退到画外（动作只保留"脱手"这一层信息）
        "shot_size": "特写",
        "camera_angle": "平视",
        "composition": "物件特写：断剑斜插在礁石缝隙里占画面中轴，剑身挂着水，"
                       "背景海浪虚化，无人入画",
        "subject_action": "断剑斜插在礁石缝隙里，剑身震了一下，水花从剑柄周围溅开",
        "characters_json": "[]",
        "props_json": json.dumps(["断剑"], ensure_ascii=False),
    },
}


def main() -> None:
    if len(sys.argv) < 2:
        print("用法：recast_shots_411.py <episode_id> [--dry|--restore]")
        return
    eid = int(sys.argv[1])
    dry = "--dry" in sys.argv
    restore = "--restore" in sys.argv
    snap = os.path.join(ROOT, "data", f"ep{eid}_recast_before.json")
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row

    if restore:
        if not os.path.exists(snap):
            print(f"没有快照：{snap}")
            return
        old = json.load(open(snap, "r", encoding="utf-8"))
        for idx, row in old.items():
            sets = ", ".join(f"{c}=?" for c in COLS)
            con.execute(f"update shots set {sets} where episode_id=? and idx=?",
                        [row[c] for c in COLS] + [eid, int(idx)])
        con.commit()
        print(f"已回滚 {len(old)} 镜（ep{eid}）")
        return

    rows = {r["idx"]: r for r in con.execute(
        f"select idx,{','.join(COLS)} from shots where episode_id=? order by idx", (eid,))}
    todo = {i: v for i, v in NEW.items() if i in rows}
    if not todo:
        print("这集里没有要改的镜号")
        return

    if not dry and not os.path.exists(snap):
        json.dump({str(i): {c: rows[i][c] for c in COLS} for i in todo},
                  open(snap, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        print(f"旧值快照 → {snap}")

    for idx, new in todo.items():
        old = rows[idx]
        print(f"\ns{idx}")
        for c, v in new.items():
            if (old[c] or "") == v:
                continue
            print(f"  {c}: {old[c]!r}")
            print(f"      → {v!r}")
        if not dry:
            sets = ", ".join(f"{c}=?" for c in new)
            con.execute(f"update shots set {sets} where episode_id=? and idx=?",
                        list(new.values()) + [eid, idx])
    if not dry:
        con.commit()
        print(f"\n已改 {len(todo)} 镜（ep{eid}）")
    else:
        print("\n[dry] 未写库")


if __name__ == "__main__":
    main()
