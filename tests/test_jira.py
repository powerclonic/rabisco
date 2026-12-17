"""Integração com o Jira: configuração, autenticação, paginação e guarda do token (sem rede)."""
import base64
import io
import json
import sys
import urllib.error
import urllib.parse

from rabisco.jira import (
    DEFAULT_JQL, JiraClient, JiraConfig, JiraError, load_config, parse_issue, protect, save_config,
    unprotect,
)


def issue_json(key, summary="Título", status="Em andamento", cat="indeterminate", due=None, iid=None):
    return {"id": iid or key.split("-")[1], "key": key, "fields": {
        "summary": summary, "duedate": due,
        "status": {"name": status, "statusCategory": {"key": cat, "name": cat}}}}


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpener:
    """Responde pelo caminho + parâmetros; guarda as requisições para conferir."""

    def __init__(self, handler):
        self.handler = handler
        self.requests = []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        parts = urllib.parse.urlsplit(req.full_url)
        params = dict(urllib.parse.parse_qsl(parts.query))
        status, payload = self.handler(parts.path, params)
        body = json.dumps(payload).encode()
        if status != 200:
            raise urllib.error.HTTPError(req.full_url, status, "erro", {}, io.BytesIO(body))
        return FakeResp(body)


def cloud_cfg(**kw):
    return JiraConfig(url="https://empresa.atlassian.net/", email="eu@empresa.com", token="SEGREDO", **kw)


def server_cfg(**kw):
    return JiraConfig(url="https://jira.empresa.com/jira", token="SEGREDO", **kw)


def test_detecta_cloud_ou_server_pela_url():
    assert cloud_cfg().is_cloud()
    assert cloud_cfg().api == "https://empresa.atlassian.net/rest/api/3"
    assert not server_cfg().is_cloud()
    assert server_cfg().api == "https://jira.empresa.com/jira/rest/api/2"
    assert JiraConfig(url="https://jira.empresa.com", kind="cloud").is_cloud()
    assert not JiraConfig(url="https://x.atlassian.net", kind="server").is_cloud()


def test_autenticacao_bearer_no_server_e_basic_no_cloud():
    assert server_cfg().auth_header() == "Bearer SEGREDO"
    raw = base64.b64decode(cloud_cfg().auth_header().split()[1]).decode()
    assert raw == "eu@empresa.com:SEGREDO"


def test_o_que_falta_na_configuracao():
    assert JiraConfig().problem()
    assert "e-mail" in JiraConfig(url="https://x.atlassian.net", token="t").problem()
    assert server_cfg().problem() is None
    assert not JiraConfig(url="https://x.atlassian.net", token="t").ready()
    assert server_cfg().ready()


def test_parse_issue_e_link_do_card():
    i = parse_issue(issue_json("ABC-12", "  revisar   PR ", due="2026-12-20"), server_cfg())
    assert (i.key, i.summary, i.status, i.category, i.due) == ("ABC-12", "revisar PR", "Em andamento",
                                                                "indeterminate", "2026-12-20")
    assert i.url == "https://jira.empresa.com/jira/browse/ABC-12"
    assert parse_issue({"fields": {}}, server_cfg()) is None
    assert parse_issue(issue_json("ABC-1", due="lixo"), server_cfg()).due is None


def test_token_guardado_fora_do_texto_e_recuperado(tmp_path):
    path = tmp_path / "jira.json"
    save_config(path, server_cfg(jql="project = ABC"))
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert "token" not in raw and raw["token_protected"]
    if sys.platform == "win32":
        assert "SEGREDO" not in path.read_text(encoding="utf-8")
    cfg = load_config(path)
    assert (cfg.token, cfg.jql, cfg.url) == ("SEGREDO", "project = ABC", "https://jira.empresa.com/jira")
    assert unprotect(protect("abc")) == "abc"
    assert unprotect("lixo") == "" and unprotect("") == ""


def test_config_ausente_ou_corrompida_volta_ao_padrao(tmp_path):
    assert load_config(tmp_path / "nao-existe.json").jql == DEFAULT_JQL
    bad = tmp_path / "jira.json"
    bad.write_text("{", encoding="utf-8")
    assert load_config(bad).url == ""


def test_server_pagina_com_startAt_e_so_faz_GET():
    pages = {0: ["A-1", "A-2"], 2: ["A-3"]}

    def handler(path, params):
        assert path == "/jira/rest/api/2/search"
        keys = pages[int(params["startAt"])]
        return 200, {"total": 3, "issues": [issue_json(k) for k in keys]}

    op = FakeOpener(handler)
    issues, truncated = JiraClient(server_cfg(), op).search("project = A")
    assert [i.key for i in issues] == ["A-1", "A-2", "A-3"] and not truncated
    assert all(r.get_method() == "GET" for r in op.requests)
    assert op.requests[0].get_header("Authorization") == "Bearer SEGREDO"


def test_cloud_pagina_com_nextPageToken():
    def handler(path, params):
        assert path == "/rest/api/3/search/jql"
        if "nextPageToken" not in params:
            return 200, {"issues": [issue_json("B-1")], "nextPageToken": "p2", "isLast": False}
        return 200, {"issues": [issue_json("B-2")], "isLast": True}

    issues, _ = JiraClient(cloud_cfg(), FakeOpener(handler)).search("x")
    assert [i.key for i in issues] == ["B-1", "B-2"]


def test_erro_401_e_legivel_e_nao_vaza_o_token():
    op = FakeOpener(lambda path, params: (401, {"errorMessages": ["não autorizado"]}))
    try:
        JiraClient(server_cfg(), op).myself()
    except JiraError as e:
        assert "401" in str(e) and "SEGREDO" not in str(e)
    else:
        raise AssertionError("deveria falhar")


def test_by_keys_cai_para_uma_a_uma_quando_uma_chave_sumiu():
    def handler(path, params):
        if path.endswith("/search"):
            return 400, {"errorMessages": ["An issue with key 'A-9' does not exist"]}
        key = path.rsplit("/", 1)[1]
        if key == "A-9":
            return 404, {}
        return 200, issue_json(key, status="Feito", cat="done")

    got = JiraClient(server_cfg(), FakeOpener(handler)).by_keys(["A-1", "A-9", "nao é chave"])
    assert [(i.key, i.category) for i in got] == [("A-1", "done")]


def test_sync_rele_so_as_que_nao_vieram_no_jql():
    seen = []

    def handler(path, params):
        seen.append(params["jql"])
        if params["jql"].startswith("key in"):
            return 200, {"total": 1, "issues": [issue_json("A-5", cat="done")]}
        return 200, {"total": 1, "issues": [issue_json("A-1")]}

    res = JiraClient(server_cfg(jql="assignee = currentUser()"), FakeOpener(handler)).sync(["A-1", "A-5"])
    assert [i.key for i in res.issues] == ["A-1"] and [i.key for i in res.tracked] == ["A-5"]
    assert seen[-1] == "key in (A-5)"
