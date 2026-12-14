import json
import os
import urllib.request

# 密钥只从环境变量读取（与 backend/.env 保持一致），绝不硬编码
api_key = os.getenv("SILICONFLOW_API_KEY", "")
if not api_key:
    raise SystemExit("请先设置 SILICONFLOW_API_KEY 环境变量")

req = urllib.request.Request(
    "https://api.siliconflow.cn/v1/models",
    headers={
        "Authorization": f"Bearer {api_key}",
    },
)
with urllib.request.urlopen(req, timeout=30) as resp:
    data = json.loads(resp.read().decode())

ids = sorted(m["id"] for m in data.get("data", []))
for mid in ids:
    print(mid)
print(f"\n--- 共 {len(ids)} 个模型 ---")
