# -*- coding: utf-8 -*-
"""#410 定点改镜头卡：把"一帧画不出"的多拍动作收成单拍、把不在画面里的人撤掉。

用法：python scripts/fix_cards_410.py 65 [--dry]
每条改动都打印 before/after，便于复核。
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sqlite3
import sys

DB = pathlib.Path(__file__).resolve().parents[1] / "data" / "drama_studio.sqlite3"

# idx -> (characters, subject_action, 备注)
EDITS: dict[int, tuple[list[str] | None, str | None, str]] = {
    2: (["沈砚"],
        "沈砚的嘴唇翕动，下颌绷紧，目光钉在画外逼近的水柱上",
        "撤水鬼（近景只有嘴唇在动，多一张水鬼脸必然抢主体）；动作收单拍"),
    9: ([],
        "断剑的剑尖刺入水柱中心，接触点炸开一圈微弱的蓝光",
        "改纯物件镜：水鬼资产板是人形女子，带它进近景必然画成人/3D"),
    15: (None,
         "沈砚转头看向沈鹤年，低声唤出一声师父",
         "三段动作（唤师父/眼睑颤动/目光移开）收成单拍"),
    16: (None,
         "沈鹤年俯身伸手，五指扣紧沈砚手里的断剑",
         "前倾+攥住两拍收成一拍，只留攥剑这一刻"),
    18: (None,
         "沈鹤年垂着眼，嘴角微抬，摇头否认",
         "原文'恢复平静、语气淡漠地否认'是过程与听觉，收成可见的脸部单拍"),
    23: (None,
         "沈砚向前倾倒，断剑从他手中滑落，砸在礁石上弹起水花",
         "两拍（倾倒/沈鹤年触碰纹路）只留第一拍；两人同框的倾倒+触碰单帧画不出"),
    21: (None,
         "沈砚跪坐在礁石旁，沈鹤年站在他身侧，低头看着他",
         "原卡'走出+目光投向跪倒的沈砚'两拍，且站位模板把两人画成并排站立对望；"
         "改成静态画面：一人跪坐、一人立其侧俯视"),
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("eid", type=int)
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    c = sqlite3.connect(str(DB))
    c.row_factory = sqlite3.Row
    for idx, (chars, act, note) in EDITS.items():
        r = c.execute("select id, characters_json, subject_action from shots "
                      "where episode_id=? and idx=?", (a.eid, idx)).fetchone()
        if not r:
            print(f"s{idx} 不存在，跳过")
            continue
        before_chars = json.loads(r["characters_json"] or "[]")
        before_act = r["subject_action"] or ""
        new_chars = before_chars if chars is None else chars
        new_act = before_act if act is None else act
        print(f"== s{idx}：{note}")
        if new_chars != before_chars:
            print(f"   chars {before_chars} -> {new_chars}")
        if new_act != before_act:
            print(f"   action {before_act} -> {new_act}")
        if a.dry:
            continue
        c.execute("update shots set characters_json=?, subject_action=? where id=?",
                  (json.dumps(new_chars, ensure_ascii=False), new_act, r["id"]))
    if not a.dry:
        c.commit()
        print("已写入")
    return 0


if __name__ == "__main__":
    sys.exit(main())
