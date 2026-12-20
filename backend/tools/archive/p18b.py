import json, urllib.request, time
B="http://127.0.0.1:8766"
def post(u, body):
    req=urllib.request.Request(B+u, data=json.dumps(body).encode(), headers={"Content-Type":"application/json"}, method="POST")
    return json.load(urllib.request.urlopen(req, timeout=120))
def get(u):
    return json.load(urllib.request.urlopen(B+u, timeout=60))
idea=("民国十八年，关中旱灾。摸金校尉出身的陈九斤带着哑巴徒弟小满，"
      "受雇下到一座被流沙半埋的汉墓。墓道里机关层层，青铜灯还亮着——有人比他们先到。"
      "越往里走，罗盘失灵、同伴看见的不是同伴，最后发现墓里守着的不是粽子，是一段被活埋的旧事。"
      "悬疑、惊悚、写实年代感，不要仙侠法术。")
t=post("/api/projects/18/outline", {"idea":idea,"num_episodes":2,"genre":"xuanyi"})
print("task", t)
tid=t["task_id"]
while True:
    d=get(f"/api/tasks/{tid}")
    st=d.get("status"); pr=d.get("progress")
    print(st, pr, (d.get("message") or "")[:60])
    if st in ("done","error","interrupted","canceled"): break
    time.sleep(8)
print(json.dumps(get("/api/projects/18/episodes"), ensure_ascii=False)[:1500])
