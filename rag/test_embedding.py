
import os
import requests
from dotenv import load_dotenv

load_dotenv()

url = os.getenv("EMBED_API_URL").rstrip("/")
key = os.getenv("EMBED_API_KEY")

try:
    r = requests.post(
        f"{url}/embed",
        headers={"Authorization": f"Bearer {key}"},
        json={"texts": ["my name is janmejay"]},
        timeout=(15, 120)
    )

    print("Status:", r.status_code)
    print("Response:", r.text[:1500])

except requests.exceptions.RequestException as e:
    print("Connection error:", repr(e))
