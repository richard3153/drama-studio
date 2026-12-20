import io
for p,old,new in [
 ("app/services/asset_service.py",
  r'r"\b(\d{1,2})\s*(?:s\b|岁|years?[- ]old\b)"',
  r'r"\b(\d{1,2})[-\s]*(?:s\b|岁|years?[- ]old\b)"'),
 ("app/services/script_service.py",
  r'r"\b(\d{1,2})\s*(?:s\b|岁|years?[- ]old\b)"',
  r'r"\b(\d{1,2})[-\s]*(?:s\b|岁|years?[- ]old\b)"'),
]:
    s=io.open(p,encoding="utf-8").read()
    n=s.count(old)
    s=s.replace(old,new)
    io.open(p,"w",encoding="utf-8").write(s)
    print(p,"replaced",n)
