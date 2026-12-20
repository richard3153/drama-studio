import json, urllib.request, time
B="http://127.0.0.1:8766"
def post(u, body):
    req=urllib.request.Request(B+u, data=json.dumps(body).encode(), headers={"Content-Type":"application/json"}, method="POST")
    return json.load(urllib.request.urlopen(req, timeout=120))
def put(u, body):
    req=urllib.request.Request(B+u, data=json.dumps(body).encode(), headers={"Content-Type":"application/json"}, method="PUT")
    return json.load(urllib.request.urlopen(req, timeout=120))
p=post("/api/projects", {"name":"冒烟P18-电影写实-盗墓","description":"盗墓题材，电影写实风格，用于全链路冒烟","aspect_ratio":"16:9"})
print("project", p)
pid=p["id"]
print(put(f"/api/projects/{pid}", {"style_preset":"cinematic_film","genre":"xuanyi_suspect"}))
