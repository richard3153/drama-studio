"""#332 真机实测：剧本环节的 system 是否真的带上导演思维（不落库）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from app.db import Episode, Project, SessionLocal  # noqa: E402
from app.services import script_service as S  # noqa: E402
from app.adapters.ollama_adapter import OllamaAdapter  # noqa: E402


def main():
    with SessionLocal() as db:
        pid = int(sys.argv[1]) if len(sys.argv) > 1 else 19
        ep = db.query(Episode).filter(Episode.project_id == pid).order_by(Episode.idx).first()
        proj = db.get(Project, pid)
        prompt = (f"本集标题：{ep.title}\n本集大纲：\n{(ep.outline or '')[:400]}\n\n"
                  "请写本集**前 40 秒**的剧本片段（只写这一段，约 200 字，不要写完整集）。")
        import asyncio

        text = asyncio.run(OllamaAdapter().chat(
            prompt, system=S.SCRIPT_FORMAT_SYSTEM + " /no_think",
            model=S.effective_model(), temperature=S.LLM_TEMP, num_predict=500))
        print(f"项目 {proj.name} / ep{ep.idx} {ep.title}\n")
        print(text[:1200])


main()