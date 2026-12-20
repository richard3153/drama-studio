import asyncio, json
from app.services import script_service as ss
shots=[{"action":"陈九斤满脸血污死死拽住惊恐徒弟","image_slots":{"light":"冷蓝主光 + 低反差","subject_action":"陈九斤满脸血污死死拽住惊恐徒弟"},"blocking":"","state":"满脸血污"}]
asyncio.run(ss._translate_shot_slots(shots))
print(json.dumps(shots[0].get("_en"), ensure_ascii=False))
