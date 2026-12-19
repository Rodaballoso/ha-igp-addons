"""Cliente HTTP de iGP Manager con guardia de tokens.

Solo lee páginas (action=fetch) y solo puede enviar UNA acción: entrenar.
Cualquier otra petición de escritura se rechaza antes de salir.
"""
import json
import logging
import re
import time
import uuid
import urllib.parse
import urllib.error
import urllib.request
from http.cookiejar import MozillaCookieJar

BASE = "https://igpmanager.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

ALLOWED_POST = re.compile(
    r"^/index\.php\?action=send&addon=igp&type=(train&focus=(drivers|pitcrew)&jsReply=train|login&jsReply=login)&ajax=1$")
# Bloqueado SIEMPRE: tienda/curas/compras y cualquier cambio de diseño, investigación, reglaje o estrategia.
# El bot solo puede iniciar sesión y entrenar; el diseño y la investigación los gestiona el manager a mano.
FORBIDDEN = re.compile(r"type=shop|item=heal|heal|token|pack=|buy|purchase|iap|type=(design|research|car|setup|strategy|saveAll|upgrade|repair|sponsor|transfer)", re.I)
FIREUP = "/index.php?action=fireUp&addon=igp&ajax=1&jsReply=fireUp&uwv=false"
LOGIN_URL = "/index.php?action=send&addon=igp&type=login&jsReply=login&ajax=1"

log = logging.getLogger("igp")


class GuardError(Exception):
    pass


class AuthError(Exception):
    pass


class TransientError(Exception):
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
        self._base_cookies()
        self.last_login_try = 0
        self.bad_credentials = False
        self.requests = 0

    def _base_cookies(self):
        from http.cookiejar import Cookie
        for name, value in (("tz", "1"), ("appChannel", "release")):
            self.jar.set_cookie(Cookie(0, name, value, None, False, "igpmanager.com", True, False, "/", True,
                                       False, None, False, None, None, {}))

    # ── bajo nivel ──
    def _req(self, path, data=None, multipart=False):
        headers = {"User-Agent": UA, "Accept": "application/json, text/javascript, */*; q=0.01",
                   "X-Requested-With": "XMLHttpRequest", "Referer": BASE + "/app/", "Origin": BASE}
        body = None
        if data is not None:
            if multipart:
                boundary = "----igpbot" + uuid.uuid4().hex
                parts = []
                for k, v in data:
                    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n')
                parts.append(f"--{boundary}--\r\n")
                body = "".join(parts).encode()
                headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
            else:
                body = urllib.parse.urlencode(data, doseq=True).encode()
                headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
        req = urllib.request.Request(BASE + path, data=body, headers=headers, method="POST" if body is not None else "GET")
        self.requests += 1
        status = 200
        try:
            with self.opener.open(req, timeout=30) as r:
                raw = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read().decode("utf-8", "replace")
        try:
            self.jar.save(ignore_discard=True, ignore_expires=True)
        except Exception:
            pass
        time.sleep(1.0)  # ritmo humano entre peticiones
        try:
            out = json.loads(raw)
            if isinstance(out, dict):
                out["_status"] = status
            return out
        except ValueError:
            return {"_status": status, "_raw": raw[:400]}

    def fetch(self, page, retries=4):
        for i in range(retries + 1):
            r = self._req(f"/index.php?action=fetch&{page}&csrfName=&csrfToken=")
            if r.get("_status", 200) < 500 and "_raw" not in r:
                return r
            log.warning("fetch %s → HTTP %s (intento %d)", page, r.get("_status"), i + 1)
            time.sleep(2 + 2 * i)
        return r

    def _post(self, path, fields, multipart=False):
        if not ALLOWED_POST.match(path) or FORBIDDEN.search(path.replace("type=train", "")):
            raise GuardError(f"POST bloqueado por la guardia de tokens: {path}")
        for k, _ in fields:
            if k not in ("csrfName", "csrfToken", "loginPassword") and FORBIDDEN.search(k):
                raise GuardError(f"Campo bloqueado por la guardia de tokens: {k}")
        return self._req(path, fields, multipart)

    # ── sesión ──
    @staticmethod
    def is_logged(resp):
        return isinstance(resp, dict) and isinstance(resp.get("vars"), dict) and "table" in resp["vars"]

    def ensure_login(self, force=False):
        if not self.username or not self.password:
            raise AuthError("Falta usuario o contraseña en la configuración del complemento")
        r = self.fetch("p=training")
        if self.is_logged(r):
            return r
        if r.get("_status", 200) >= 500 or "_raw" in r:
            raise TransientError("iGP no responde ahora mismo (error 500 del servidor); se reintentará")
        if self.bad_credentials and not force:
            raise AuthError("iGP rechazó el usuario/contraseña. Corrígelos en la configuración y reinicia (no se reintenta para no bloquear tu cuenta)")
        if not force and time.time() - self.last_login_try < 600:
            raise AuthError("Sin sesión; siguiente intento de login en unos minutos (o pulsa «Iniciar sesión» en el panel)")
        self.last_login_try = time.time()
        steps = []
        self.jar.clear()                               # empezar limpio: sin restos de sesiones fallidas
        self._base_cookies()
        app = self._req("/app/")                       # cookies iniciales, como el navegador
        steps.append(f"app {app.get('_status')}")
        fu = self._req(FIREUP)                         # token CSRF de la sesión
        csrf = fu.get("csrf") or {}
        steps.append(f"fireUp {fu.get('_status')} csrf={'sí' if csrf.get('name') else 'no'}")
        resp = self._post(LOGIN_URL, [("loginUsername", self.username), ("loginPassword", self.password),
                                      ("loginRemember", "on"), ("csrfName", csrf.get("name", "")),
                                      ("csrfToken", csrf.get("token", ""))], multipart=True)
        keys = sorted(k for k in resp if k not in ("csrf", "_raw")) if isinstance(resp, dict) else []
        steps.append(f"login {resp.get('_status')} status={str(resp.get('status'))[:80]!r} csrfValid={resp.get('csrfValid')}")
        self._req(FIREUP)
        r = self.fetch("p=training")
        steps.append(f"training {r.get('_status')} sesión={'sí' if self.is_logged(r) else 'no'} "
                     f"claves={sorted(k for k in r if k not in ('csrf', 'units'))[:12]} vars={len(r.get('vars') or {})}")
        log.info("Login: %s", " · ".join(steps))
        if not self.is_logged(r):
            st = resp.get("status") if isinstance(resp, dict) else None
            err = (st.get("errorList") or st.get("fieldErrors")) if isinstance(st, dict) else None
            if err and "match" in str(err).lower():
                self.bad_credentials = True
            detail = re.sub(r"\s+", " ", re.sub("<[^>]+>", " ", str(err))).strip() if err else " · ".join(steps)
            raise AuthError(f"Login fallido: {detail}")
        log.info("Login correcto")
        return r

    # ── única acción permitida ──
    def train(self, focus_type, rows, intensity, csrf):
        """Entrena igual que el botón del juego: GET con los campos en la URL, en el mismo orden."""
        base = f"/index.php?action=send&addon=igp&type=train&focus={focus_type}&jsReply=train&ajax=1"
        if not ALLOWED_POST.match(base) or FORBIDDEN.search(base.replace("type=train", "")):
            raise GuardError(f"Acción bloqueada por la guardia de tokens: {base}")
        fields = [("intensity", str(intensity)), ("c[]", "0")]
        for r in rows:
            fields += [("c[]", r["id"]), (r["id"], r["focus"])]
        for k, _ in fields:
            if FORBIDDEN.search(k):
                raise GuardError(f"Campo bloqueado por la guardia de tokens: {k}")
        fields += [("csrfName", csrf["name"]), ("csrfToken", csrf["token"])]
        return self._req(base + "&" + urllib.parse.urlencode(fields))
