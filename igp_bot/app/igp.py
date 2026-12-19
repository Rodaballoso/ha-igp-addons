"""Cliente HTTP de iGP Manager con guardia de tokens.

Solo lee páginas (action=fetch) y solo puede enviar UNA acción: entrenar.
Cualquier otra petición de escritura se rechaza antes de salir.
"""
import json
import logging
import re
import time
import urllib.parse
import urllib.error
import urllib.request
from http.cookiejar import MozillaCookieJar

BASE = "https://igpmanager.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

ALLOWED_POST = re.compile(
    r"^/index\.php\?action=send&addon=igp&type=(train&focus=(drivers|pitcrew)&jsReply=train|login&jsReply=login)&ajax=1$")
FORBIDDEN = re.compile(r"type=shop|item=heal|heal|token|pack=|buy|purchase|iap", re.I)
LOGIN_URL = "/index.php?action=send&addon=igp&type=login&jsReply=login&ajax=1"

log = logging.getLogger("igp")


class GuardError(Exception):
    pass


class AuthError(Exception):
    pass


class IGP:
    def __init__(self, username, password, cookie_path="/data/cookies.txt"):
        self.username, self.password = username, password
        self.jar = MozillaCookieJar(cookie_path)
        try:
            self.jar.load(ignore_discard=True, ignore_expires=True)
        except Exception:
            pass
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.last_login_try = 0
        self.requests = 0

    # ── bajo nivel ──
    def _req(self, path, data=None):
        headers = {"User-Agent": UA, "Accept": "application/json, text/javascript, */*; q=0.01",
                   "X-Requested-With": "XMLHttpRequest", "Referer": BASE + "/app/"}
        body = None
        if data is not None:
            body = urllib.parse.urlencode(data, doseq=True).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
        req = urllib.request.Request(BASE + path, data=body, headers=headers, method="POST" if body is not None else "GET")
        self.requests += 1
        with self.opener.open(req, timeout=30) as r:
            raw = r.read().decode("utf-8", "replace")
        try:
            self.jar.save(ignore_discard=True, ignore_expires=True)
        except Exception:
            pass
        time.sleep(0.4)  # ritmo humano entre peticiones
        try:
            return json.loads(raw)
        except ValueError:
            return {"_raw": raw[:500]}

    def fetch(self, page):
        return self._req(f"/index.php?action=fetch&{page}&csrfName=&csrfToken=")

    def _post(self, path, fields):
        if not ALLOWED_POST.match(path) or FORBIDDEN.search(path.replace("type=train", "")):
            raise GuardError(f"POST bloqueado por la guardia de tokens: {path}")
        for k, _ in fields:
            if k not in ("csrfName", "csrfToken", "loginPassword") and FORBIDDEN.search(k):
                raise GuardError(f"Campo bloqueado por la guardia de tokens: {k}")
        return self._req(path, fields)

    # ── sesión ──
    @staticmethod
    def is_logged(resp):
        return isinstance(resp, dict) and isinstance(resp.get("vars"), dict) and "table" in resp["vars"]

    def ensure_login(self):
        if not self.username or not self.password:
            raise AuthError("Falta usuario o contraseña en la configuración del complemento")
        try:
            r = self.fetch("p=training")
            if self.is_logged(r):
                return r
        except urllib.error.HTTPError:
            pass  # sin sesión iGP puede responder 500
        if False:
            raise AuthError("Falta usuario o contraseña en la configuración del complemento")
        if time.time() - self.last_login_try < 1800:
            raise AuthError("Sesión caída; reintento de login en espera (máx. 1 cada 30 min)")
        self.last_login_try = time.time()
        pre = self.fetch("p=login")
        csrf = pre.get("csrf") or {}
        resp = self._post(LOGIN_URL, [("loginUsername", self.username), ("loginPassword", self.password),
                                      ("loginRemember", "on"), ("csrfName", csrf.get("name", "")),
                                      ("csrfToken", csrf.get("token", ""))])
        r = self.fetch("p=training")
        if not self.is_logged(r):
            err = resp.get("errorList") if isinstance(resp, dict) else None
            raise AuthError(f"Login fallido{': ' + re.sub('<[^>]+>', ' ', str(err)) if err else ''}")
        log.info("Login correcto")
        return r

    # ── única acción permitida ──
    def train(self, focus_type, rows, intensity, csrf):
        fields = [("intensity", str(intensity))]
        for r in rows:
            fields += [("c[]", r["id"]), (r["id"], r["focus"])]
        fields += [("csrfName", csrf["name"]), ("csrfToken", csrf["token"])]
        return self._post(f"/index.php?action=send&addon=igp&type=train&focus={focus_type}&jsReply=train&ajax=1", fields)
