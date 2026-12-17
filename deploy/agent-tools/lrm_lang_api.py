"""/api/lrm/lang: the language agents write their daily memory in (agent/lrm_lang.py).
Console login. Installed as channel/web/api/lrm_lang.py."""
import json

import web

from channel.web.core._common import _require_auth
from agent import lrm_lang

lrm_lang.start()


class LrmLangHandler:
    def GET(self):
        _require_auth()
        web.header("Content-Type", "application/json; charset=utf-8")
        return json.dumps({"memory": lrm_lang.get(), "options": lrm_lang.LANGS})

    def POST(self):
        _require_auth()
        web.header("Content-Type", "application/json; charset=utf-8")
        try:
            code = (json.loads(web.data() or b"{}") or {}).get("memory")
            return json.dumps({"memory": lrm_lang.set_lang(code)})
        except (ValueError, AttributeError):
            web.ctx.status = "400 Bad Request"
            return json.dumps({"error": "Pick one of: " + ", ".join(lrm_lang.LANGS)})
