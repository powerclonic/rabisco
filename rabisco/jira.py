"""Integração com o Jira, só leitura: busca tarefas por JQL e atualiza status. Sem dependência de Qt.

Nada aqui escreve no Jira: só GET em /myself, /search e /issue.

Autenticação (configurável em ⋯ → Jira → Configurar):
  - Jira Cloud (*.atlassian.net): e-mail + API token, em Basic auth.
  - Jira Data Center / Server: Personal Access Token (PAT), em Bearer.
  O tipo é detectado pela URL ("auto"), mas dá para forçar.

O token nunca vai para o dados.json nem para o repositório: fica em %APPDATA%\\Rabisco\\jira.json,
cifrado com a DPAPI do Windows (só o seu usuário, nesta máquina, consegue ler). Fora do Windows
(testes/dev) fica em base64 num arquivo com permissão 600. Erros nunca incluem o token.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

DEFAULT_JQL = "assignee = currentUser() AND statusCategory != Done ORDER BY updated DESC"
# só o que está na sprint aberta (precisa do Jira Software, onde existe o campo sprint)
SPRINT_JQL = ("assignee = currentUser() AND sprint in openSprints() "
              "AND statusCategory != Done ORDER BY updated DESC")
DEFAULT_GROUP = "Jira"
MAX_IMPORT = 100          # teto de tarefas trazidas por sincronização (o JQL decide quais)
PAGE = 50
TIMEOUT = 20              # segundos por requisição
FIELDS = "summary,status,duedate"
KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*-\d+$")

# statusCategory.key do Jira -> status do Rabisco
CATEGORY_TO_STATUS = {"new": "todo", "indeterminate": "doing", "done": "done"}


class JiraError(Exception):
    """Erro legível para mostrar no rodapé (nunca contém o token)."""


@dataclass
class JiraConfig:
    url: str = ""                 # ex.: https://empresa.atlassian.net ou https://jira.empresa.com
    kind: str = "auto"            # auto | cloud | server
    email: str = ""               # só Cloud
    token: str = ""               # PAT (Server/DC) ou API token (Cloud); em memória, em claro
    jql: str = DEFAULT_JQL
    group: str = DEFAULT_GROUP    # grupo em que as tarefas importadas entram ("" = sem grupo)

    @property
    def base(self) -> str:
        return self.url.strip().rstrip("/")

    def is_cloud(self) -> bool:
        if self.kind in ("cloud", "server"):
            return self.kind == "cloud"
        host = (urllib.parse.urlsplit(self.base).hostname or "").lower()
        return host.endswith(".atlassian.net") or host.endswith(".jira.com")

    @property
    def api(self) -> str:
        return f"{self.base}/rest/api/{3 if self.is_cloud() else 2}"

    def ready(self) -> bool:
        return bool(self.base and self.token and (self.email or not self.is_cloud()))

    def problem(self) -> str | None:
        """O que falta para conseguir conectar (None = ok)."""
        parts = urllib.parse.urlsplit(self.base)
        if not self.base or parts.scheme not in ("http", "https") or not parts.netloc:
            return "Informe a URL do Jira (ex.: https://empresa.atlassian.net)."
        if not self.token:
            return "Informe o token."
        if self.is_cloud() and not self.email.strip():
            return "No Jira Cloud o token vai junto com o seu e-mail: informe o e-mail."
        return None

    def auth_header(self) -> str:
        if self.is_cloud():
            raw = f"{self.email.strip()}:{self.token}".encode()
            return "Basic " + base64.b64encode(raw).decode("ascii")
        return f"Bearer {self.token}"

    def browse_url(self, key: str) -> str:
        return f"{self.base}/browse/{urllib.parse.quote(key)}"


@dataclass
class JiraIssue:
    id: str
    key: str
    summary: str
    status: str           # nome do status (ex.: "Em andamento")
    category: str         # statusCategory.key: new | indeterminate | done
    category_name: str    # statusCategory.name (ex.: "Itens concluídos")
    due: str | None       # AAAA-MM-DD ou None
    url: str


def parse_issue(d: dict, cfg: JiraConfig) -> JiraIssue | None:
    if not isinstance(d, dict) or not d.get("key"):
        return None
    f = d.get("fields") or {}
    st = f.get("status") or {}
    cat = st.get("statusCategory") or {}
    due = f.get("duedate") or None
    if due is not None and not re.match(r"^\d{4}-\d{2}-\d{2}$", str(due)):
        due = None
    key = str(d["key"])
    return JiraIssue(
        id=str(d.get("id") or ""), key=key, summary=" ".join(str(f.get("summary") or key).split()),
        status=str(st.get("name") or ""), category=str(cat.get("key") or ""),
        category_name=str(cat.get("name") or ""), due=due, url=cfg.browse_url(key))


# ---------------------------------------------------------------- guarda do token

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_Blob), wintypes.LPCWSTR, ctypes.POINTER(_Blob), ctypes.c_void_p,
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob), ctypes.c_void_p,
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p
    _UI_FORBIDDEN = 0x1

    def _dpapi(data: bytes, protect: bool) -> bytes:
        buf = ctypes.create_string_buffer(data, len(data))
        src = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        out = _Blob()
        if protect:
            ok = _crypt32.CryptProtectData(ctypes.byref(src), "Rabisco Jira", None, None, None,
                                           _UI_FORBIDDEN, ctypes.byref(out))
        else:
            ok = _crypt32.CryptUnprotectData(ctypes.byref(src), None, None, None, None,
                                             _UI_FORBIDDEN, ctypes.byref(out))
        if not ok:
            raise OSError(ctypes.get_last_error(), "DPAPI falhou")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def protect(secret: str) -> str:
    if not secret:
        return ""
    if sys.platform == "win32":
        return "dpapi:" + base64.b64encode(_dpapi(secret.encode(), True)).decode("ascii")
    return "b64:" + base64.b64encode(secret.encode()).decode("ascii")


def unprotect(stored: str) -> str:
    """'' se não houver ou não der para abrir (ex.: arquivo copiado de outro usuário/PC)."""
    if not stored or ":" not in stored:
        return ""
    kind, _, data = stored.partition(":")
    try:
        raw = base64.b64decode(data)
        if kind == "dpapi" and sys.platform == "win32":
            return _dpapi(raw, False).decode()
        if kind == "b64":
            return raw.decode()
    except (OSError, ValueError):
        pass
    return ""


def load_config(path: Path) -> JiraConfig:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return JiraConfig()
    if not isinstance(raw, dict):
        return JiraConfig()
    names = {f.name for f in fields(JiraConfig)} - {"token"}
    cfg = JiraConfig(**{k: str(v) for k, v in raw.items() if k in names and v is not None})
    if cfg.kind not in ("auto", "cloud", "server"):
        cfg.kind = "auto"
    cfg.jql = cfg.jql.strip() or DEFAULT_JQL
    cfg.token = unprotect(str(raw.get("token_protected") or ""))
    return cfg


def save_config(path: Path, cfg: JiraConfig) -> None:
    data = asdict(cfg)
    data["token_protected"] = protect(data.pop("token"))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    if sys.platform != "win32":
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


# ---------------------------------------------------------------- cliente HTTP (só GET)

@dataclass
class SyncResult:
    issues: list[JiraIssue] = field(default_factory=list)   # trazidas pelo JQL
    tracked: list[JiraIssue] = field(default_factory=list)  # já no Rabisco, relidas por chave
    truncated: bool = False                                 # JQL tinha mais que MAX_IMPORT


class JiraClient:
    def __init__(self, cfg: JiraConfig, opener=None):
        self.cfg = cfg
        self._open = opener or urllib.request.urlopen

    def _get(self, path: str, params: dict | None = None) -> dict:
        url = f"{self.cfg.api}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, method="GET", headers={
            "Accept": "application/json",
            "Authorization": self.cfg.auth_header(),
            "User-Agent": "Rabisco",
        })
        try:
            with self._open(req, timeout=TIMEOUT) as resp:
                body = resp.read()
        except urllib.error.HTTPError as e:
            raise JiraError(self._http_message(e)) from None
        except urllib.error.URLError as e:
            raise JiraError(f"Não consegui falar com o Jira ({e.reason}).") from None
        except (TimeoutError, OSError) as e:
            raise JiraError(f"Não consegui falar com o Jira ({e.__class__.__name__}).") from None
        try:
            return json.loads(body.decode("utf-8") or "{}")
        except ValueError:
            raise JiraError("O Jira respondeu algo que não é JSON. Confira a URL.") from None

    def _http_message(self, e: urllib.error.HTTPError) -> str:
        detail = ""
        try:
            payload = json.loads(e.read().decode("utf-8") or "{}")
            msgs = list(payload.get("errorMessages") or []) + list((payload.get("errors") or {}).values())
            detail = " ".join(str(m) for m in msgs)[:200]
        except (ValueError, OSError, AttributeError):
            pass
        base = {
            401: "Token recusado (401). Confira o token"
                 + (" e o e-mail." if self.cfg.is_cloud() else "."),
            403: "Sem permissão (403). O token pode ter expirado ou não ter acesso.",
            404: "Endereço não encontrado (404). Confira a URL e o tipo (Cloud / Data Center).",
        }.get(e.code, f"O Jira respondeu {e.code}.")
        return f"{base} {detail}".strip()

    def myself(self) -> str:
        """Testa a conexão; devolve o nome de quem está autenticado."""
        d = self._get("/myself")
        return str(d.get("displayName") or d.get("name") or d.get("emailAddress") or "?")

    def search(self, jql: str, limit: int = MAX_IMPORT) -> tuple[list[JiraIssue], bool]:
        """-> (issues, truncado?)"""
        out: list[JiraIssue] = []
        if self.cfg.is_cloud():  # Cloud: /search/jql com nextPageToken
            token = None
            while len(out) < limit:
                params = {"jql": jql, "fields": FIELDS, "maxResults": min(PAGE, limit - len(out))}
                if token:
                    params["nextPageToken"] = token
                d = self._get("/search/jql", params)
                out += [i for i in (parse_issue(x, self.cfg) for x in d.get("issues") or []) if i]
                token = d.get("nextPageToken")
                if d.get("isLast", not token) or not token or not d.get("issues"):
                    return out, False
            return out[:limit], True
        start = 0  # Server/DC: /search com startAt
        while len(out) < limit:
            d = self._get("/search", {"jql": jql, "fields": FIELDS, "startAt": start,
                                      "maxResults": min(PAGE, limit - len(out))})
            page = d.get("issues") or []
            out += [i for i in (parse_issue(x, self.cfg) for x in page) if i]
            start += len(page)
            if not page or start >= int(d.get("total") or 0):
                return out, False
        return out[:limit], True

    def issue(self, key: str) -> JiraIssue | None:
        try:
            d = self._get(f"/issue/{urllib.parse.quote(key)}", {"fields": FIELDS})
        except JiraError as e:
            if "(404)" in str(e):
                return None  # apagada ou sem acesso: deixa a tarefa como está
            raise
        return parse_issue(d, self.cfg)

    def by_keys(self, keys: list[str]) -> list[JiraIssue]:
        """Relê as issues já trazidas (mesmo que tenham saído do JQL, ex.: concluídas)."""
        keys = [k for k in dict.fromkeys(keys) if KEY_RE.match(k)]
        out: list[JiraIssue] = []
        for i in range(0, len(keys), PAGE):
            chunk = keys[i:i + PAGE]
            try:
                found, _ = self.search(f"key in ({', '.join(chunk)})", limit=len(chunk))
                out += found
            except JiraError:
                # uma chave que não existe mais derruba o JQL inteiro: vai uma a uma
                for k in chunk:
                    it = self.issue(k)
                    if it:
                        out.append(it)
        return out

    def sync(self, tracked_keys: list[str]) -> SyncResult:
        if self.cfg.problem():
            raise JiraError(self.cfg.problem())
        issues, truncated = self.search(self.cfg.jql)
        got = {i.key for i in issues}
        tracked = self.by_keys([k for k in tracked_keys if k not in got])
        return SyncResult(issues=issues, tracked=tracked, truncated=truncated)
