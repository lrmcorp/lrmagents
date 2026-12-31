"""Stubbed tests for the firecrawl tool (python3 test_firecrawl.py)."""
import io
import json
import os
import sys
import tempfile
import types
import urllib.error


def _mod(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    sys.modules[name] = m


class _Result:
    def __init__(self, ok, result):
        self.ok, self.result = ok, result
    success = classmethod(lambda cls, r: cls(True, r))
    fail = classmethod(lambda cls, r: cls(False, r))


for _n in ("agent", "agent.tools", "common"):
    _mod(_n)
_mod("agent.tools.base_tool", BaseTool=object, ToolResult=_Result)
_mod("common.log", logger=types.SimpleNamespace(warning=lambda *a: None))
os.environ.pop("FIRECRAWL_API_KEY", None)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "firecrawl"))
import firecrawl as f  # noqa: E402

FAILS = []


def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        FAILS.append(name)


f.STATE_FILE = tempfile.mktemp(suffix=".json")
SENT = []
REPLY = {}


def fake(req, timeout):
    SENT.append((req.full_url, json.loads(req.data), dict(req.header_items())))
    if isinstance(REPLY["v"], Exception):
        raise REPLY["v"]
    return io.BytesIO(json.dumps(REPLY["v"]).encode())


f.urllib.request.urlopen = fake
t = f.Firecrawl()

for url in ("ftp://a.com", "example", "http://10.0.0.1/x", "http://[::1]/", "http://localhost:8080/", "http://whatsapp-gateway:8080/", "https://agent.hasseedev.com/",
            "https://hrd.hrgroup.id/x", "https://dailydosepilates.com/staff/members", "https://u:p@a.com/", "https://a.com/?access_token=1",
            "https://a.com/f?X-Amz-Signature=1", "https://docs.google.com/document/d/1", "https://a.com/?q=0812-3456-7890", "https://a.com/?m=a%40b.com", "https://[bad"):
    check(f"refused: {url}", not t.execute({"action": "read", "url": url}).ok)
check("nothing left the server", SENT == [])
for url in ("https://dailydosepilates.com/", "https://www.kompas.com/read/2026/12/31/082345678/judul-berita", "https://a.co.id/harga?page=2"):
    check(f"allowed: {url}", f.refuse_url(url) == "")

REPLY["v"] = {"data": {"markdown": "x" * 30000, "metadata": {"title": "T", "sourceURL": "https://a.com/", "statusCode": 200}}}
r = t.execute({"action": "read", "url": "https://a.com/"})
d = json.loads(r.result)
check("read: text cut and said so", r.ok and len(d["content"]) == f.MAX_CHARS and d["cut"])
check("read: no key, no Authorization", "Authorization" not in SENT[-1][2] and SENT[-1][0].endswith("/v2/scrape"))
os.environ["FIRECRAWL_API_KEY"] = "fc-1"
REPLY["v"] = {"data": {"web": [{"title": "A", "url": "https://a.com", "description": "d", "markdown": "m"}]}}
r = t.execute({"action": "search", "query": "harga reformer pilates", "full": True})
check("search: results with text, key sent", json.loads(r.result)["results"][0]["content"] == "m" and SENT[-1][2]["Authorization"] == "Bearer fc-1" and SENT[-1][1]["limit"] == 3)
n = len(SENT)
check("search: personal data refused", not t.execute({"action": "search", "query": "siapa 081234567890"}).ok and len(SENT) == n)
for code, word in ((429, "limit"), (401, "key"), (500, "could not open")):
    REPLY["v"] = urllib.error.HTTPError("u", code, "", {}, None)
    r = t.execute({"action": "read", "url": "https://a.com/"})
    check(f"HTTP {code} explained", not r.ok and word in r.result)
REPLY["v"] = {"data": {"markdown": ""}}
check("empty page is a failure", not t.execute({"action": "read", "url": "https://a.com/"}).ok)
f.DAILY = 0
n = len(SENT)
check("daily allowance stops calls", "allowance" in t.execute({"action": "read", "url": "https://a.com/"}).result and len(SENT) == n)
print(f"\n{len(FAILS)} failed" if FAILS else "\nALL PASSED")
sys.exit(bool(FAILS))
