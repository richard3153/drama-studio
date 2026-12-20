from app.style_presets import style_lock_for, get_style
from app.style_vocab import combined_shot_vocab
print("LOCK char:", get_style("cinematic_film")["style_lock"])
print("LOCK scene:", style_lock_for("scene","cinematic_film"))
print("VOCAB:", combined_shot_vocab("cinematic_film","xuanyi",preset_kinds=("style",)))
