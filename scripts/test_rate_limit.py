"""Send a burst from one IP and report status codes. Safety: only targets localhost."""
import sys
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed

TARGET = "http://localhost:8080/search?q=burst"
SAFE = {"localhost", "127.0.0.1"}

ip = sys.argv[1] if len(sys.argv) > 1 else "10.9.9.9"
count = int(sys.argv[2]) if len(sys.argv) > 2 else 100

# Safety check
from urllib.parse import urlparse
host = urlparse(TARGET).hostname
assert host in SAFE, f"Refusing non-local target: {host}"


def fetch(i):
    req = urllib.request.Request(TARGET, headers={"X-Forwarded-For": ip})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return 0


results = {}
with ThreadPoolExecutor(max_workers=count) as ex:
    futures = [ex.submit(fetch, i) for i in range(count)]
    for f in as_completed(futures):
        code = f.result()
        results[code] = results.get(code, 0) + 1

print(f"Sent {count} parallel requests as {ip}")
for code, n in sorted(results.items()):
    print(f"  HTTP {code}: {n}")
