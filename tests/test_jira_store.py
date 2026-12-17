"""Como uma sincronização com o Jira entra na lista do Rabisco."""
import pytest

from rabisco.jira import JiraIssue
from rabisco.store import Store


@pytest.fixture(scope="session", autouse=True)
def qcore():
    from PySide6.QtCore import QCoreApplication
    return QCoreApplication.instance() or QCoreApplication([])


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "dados.json")


def iss(key, summary="Título", cat="new", status="A fazer", due=None, iid=None):
    return JiraIssue(id=iid or key, key=key, summary=summary, status=status, category=cat,
                     category_name=cat, due=due, url=f"https://jira/browse/{key}")


def by_key(store, key):
    return next(t for t in (*store.tasks, *store.archive) if t.jira_key == key)


def test_importa_novas_no_grupo_e_ignora_as_ja_concluidas(store):
    added, updated = store.apply_jira([iss("A-1", "revisar PR", due="2026-12-20"),
                                       iss("A-2", cat="indeterminate"), iss("A-3", cat="done")], [], "Jira")
    assert (added, updated) == (2, 0)
    g = store.group_by_name("Jira")
    t1, t2 = by_key(store, "A-1"), by_key(store, "A-2")
    assert (t1.text, t1.status, t1.due, t1.group) == ("revisar PR", "todo", "2026-12-20", g.id)
    assert t2.status == "doing"
    assert not any(t.jira_key == "A-3" for t in store.tasks)


def test_sem_grupo_quando_vazio(store):
    store.apply_jira([iss("A-1")], [], "")
    assert by_key(store, "A-1").group is None and not store.groups


def test_status_segue_o_jira_so_quando_muda_la(store):
    store.apply_jira([iss("A-1")], [])
    t = by_key(store, "A-1")
    store.set_status(t.id, "doing")                      # mexeu aqui
    store.apply_jira([iss("A-1")], [])                   # Jira igual: fica como você deixou
    assert t.status == "doing"
    store.apply_jira([], [iss("A-1", cat="done", status="Feito")])  # mudou lá: segue o Jira
    assert t.status == "done" and t.done_at and t.jira_status == "Feito"


def test_titulo_e_prazo_seguem_o_jira_a_nao_ser_que_mudados_aqui(store):
    store.apply_jira([iss("A-1", "velho", due="2026-12-20")], [])
    t = by_key(store, "A-1")
    store.apply_jira([iss("A-1", "novo", due="2026-12-22")], [])
    assert (t.text, t.due) == ("novo", "2026-12-22")
    store.update_task(t.id, text="meu título", due="2026-12-25 14:00")
    _, updated = store.apply_jira([iss("A-1", "outro", due="2026-12-30")], [])
    assert (t.text, t.due) == ("meu título", "2026-12-25 14:00")
    assert updated == 0 and t.jira_summary == "outro"


def test_excluida_aqui_nao_volta_e_desfazer_libera(store):
    store.apply_jira([iss("A-1")], [])
    t = by_key(store, "A-1")
    store.delete(t.id)
    assert store.apply_jira([iss("A-1")], []) == (0, 0)
    assert store.settings["jira_hidden"] == ["A-1"]
    store.undo()
    assert store.settings["jira_hidden"] == [] and by_key(store, "A-1")


def test_arquivada_reaberta_no_jira_volta_pra_lista(store):
    store.apply_jira([iss("A-1", cat="indeterminate")], [])
    t = by_key(store, "A-1")
    store.apply_jira([iss("A-1", cat="done")], [])
    store.clear_done()
    assert t not in store.tasks
    assert store.apply_jira([iss("A-1", cat="done")], []) == (0, 0)   # continua arquivada
    store.apply_jira([iss("A-1", cat="new")], [])
    assert any(x is t for x in store.tasks) and t.status == "todo"


def test_chave_que_mudou_no_jira_acha_pelo_id(store):
    store.apply_jira([iss("A-1", iid="100")], [])
    store.apply_jira([iss("B-7", iid="100")], [])
    assert len(store.tasks) == 1 and store.tasks[0].jira_key == "B-7"


def test_persiste_o_vinculo(store, tmp_path):
    store.apply_jira([iss("A-1", status="Em análise")], [])
    store.save_now()
    again = Store(tmp_path / "dados.json")
    t = by_key(again, "A-1")
    assert (t.jira_status, t.jira_url) == ("Em análise", "https://jira/browse/A-1")
    assert again.jira_keys() == ["A-1"]


def test_busca_acha_pela_chave(store):
    store.apply_jira([iss("ABC-42", "algo")], [])
    assert [t.jira_key for t in store.search(store.tasks, "abc-42")] == ["ABC-42"]


def test_tirar_todas_do_jira_de_uma_vez(store):
    store.apply_jira([iss("A-1"), iss("A-2")], [], "Jira")
    store.set_status(by_key(store, "A-2").id, "done")
    minha = store.add("minha")
    assert store.remove_jira() == 2
    assert [t.id for t in store.tasks] == [minha.id]
    assert [t.jira_key for t in store.archive] == ["A-2"]   # a feita segue no relatório
    assert store.undo() and len(store.tasks) == 3          # Ctrl+Z traz de volta
    store.remove_jira()
    store.apply_jira([iss("A-1")], [])                      # sync seguinte só traz o que o JQL pega
    assert sorted(t.jira_key for t in store.tasks) == ["", "A-1"]
    assert store.settings["jira_hidden"] == []


def test_sync_nao_tira_nada_da_lista(store):
    store.apply_jira([iss("A-1"), iss("A-2")], [])
    store.apply_jira([iss("A-1")], [])                      # A-2 saiu do JQL: continua aqui
    assert sorted(t.jira_key for t in store.tasks) == ["A-1", "A-2"]
