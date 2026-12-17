"""Jira na interface: execução em segundo plano e a janela de configuração."""
from __future__ import annotations

import threading
from dataclasses import replace

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
    QVBoxLayout,
)

from ..jira import DEFAULT_JQL, SPRINT_JQL, JiraClient, JiraConfig, JiraError

KINDS = [("auto", "Detectar pela URL"), ("cloud", "Jira Cloud (e-mail + API token)"),
         ("server", "Data Center / Server (PAT)")]


class JiraRunner(QObject):
    """Roda uma chamada ao Jira numa thread e devolve o resultado na thread da interface.

    `finished(job, resultado, erro)`: erro é a mensagem (str) ou None.
    """

    finished = Signal(str, object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.busy = False

    def start(self, job: str, fn) -> bool:
        if self.busy:
            return False
        self.busy = True

        def work():
            result, error = None, None
            try:
                result = fn()
            except JiraError as e:
                error = str(e)
            except Exception as e:  # noqa: BLE001 — qualquer falha vira mensagem, nunca derruba o app
                error = f"Falha inesperada ({e.__class__.__name__})."
            self._done(job, result, error)

        threading.Thread(target=work, name=f"jira-{job}", daemon=True).start()
        return True

    def _done(self, job, result, error):
        # emitido de outra thread: o Qt entrega na thread do QObject (fila)
        try:
            self.finished.emit(job, result, error)
        except RuntimeError:  # janela fechada enquanto esperava a resposta
            pass

    def release(self):
        self.busy = False


class JiraDialog(QDialog):
    """URL, tipo, e-mail, token, JQL e grupo. 'Testar' chama /myself (só leitura)."""

    def __init__(self, cfg: JiraConfig, parent=None):
        super().__init__(parent, Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowTitle("Jira")
        self.setMinimumWidth(460)
        self._cfg = cfg
        self._runner = JiraRunner(self)
        self._runner.finished.connect(self._tested)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        intro = QLabel("Só leitura: o Rabisco busca suas tarefas no Jira e nunca altera nada lá.")
        intro.setObjectName("muted")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        form = QFormLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(8)
        self.url = self._field(cfg.url, "https://empresa.atlassian.net  ou  https://jira.empresa.com")
        self.url.textChanged.connect(self._update_kind_hint)
        form.addRow("URL", self.url)

        self.kind = QComboBox()
        for key, label in KINDS:
            self.kind.addItem(label, key)
        self.kind.setCurrentIndex(max(0, self.kind.findData(cfg.kind)))
        self.kind.currentIndexChanged.connect(self._update_kind_hint)
        form.addRow("Tipo", self.kind)

        self.email = self._field(cfg.email, "seu e-mail do Atlassian (só no Cloud)")
        form.addRow("E-mail", self.email)

        self.token = self._field("", "guardado — deixe vazio para manter" if cfg.token else "cole aqui")
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Token", self.token)

        self.jql = QPlainTextEdit(cfg.jql)
        self.jql.setObjectName("field")
        self.jql.setTabChangesFocus(True)
        self.jql.setFixedHeight(64)
        self.jql.setToolTip(f"Quais tarefas trazer. Padrão:\n{DEFAULT_JQL}")
        form.addRow("JQL", self.jql)
        presets = QHBoxLayout()
        presets.setContentsMargins(0, 0, 0, 0)
        for label, jql, tip in (
                ("Só a sprint ativa", SPRINT_JQL,
                 "Suas tarefas abertas na sprint em andamento (precisa do Jira Software)"),
                ("Todas as minhas abertas", DEFAULT_JQL, "Suas tarefas abertas, de qualquer sprint")):
            b = QPushButton(label)
            b.setObjectName("link")
            b.setToolTip(f"{tip}:\n{jql}")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, q=jql: self.jql.setPlainText(q))
            presets.addWidget(b)
        presets.addStretch(1)
        form.addRow("", presets)

        self.group = self._field(cfg.group, "vazio = sem grupo")
        self.group.setToolTip("Grupo do Rabisco em que as tarefas do Jira entram (criado se não existir)")
        form.addRow("Grupo", self.group)
        lay.addLayout(form)

        self.kind_hint = QLabel()
        self.kind_hint.setObjectName("hint")
        self.kind_hint.setWordWrap(True)
        lay.addWidget(self.kind_hint)

        self.result = QLabel()
        self.result.setWordWrap(True)
        self.result.hide()
        lay.addWidget(self.result)

        btns = QHBoxLayout()
        self.test_btn = QPushButton("Testar conexão")
        self.test_btn.setObjectName("btn")
        self.test_btn.clicked.connect(self._test)
        cancel = QPushButton("Cancelar")
        cancel.setObjectName("btn")
        cancel.clicked.connect(self.reject)
        save = QPushButton("Salvar")
        save.setObjectName("primary")
        save.setDefault(True)
        save.clicked.connect(self._save)
        btns.addWidget(self.test_btn)
        btns.addStretch(1)
        btns.addWidget(cancel)
        btns.addWidget(save)
        lay.addLayout(btns)
        self._update_kind_hint()

    @staticmethod
    def _field(text: str, placeholder: str) -> QLineEdit:
        f = QLineEdit(text)
        f.setObjectName("field")
        f.setPlaceholderText(placeholder)
        return f

    def config(self) -> JiraConfig:
        """Config como está na tela (token vazio = mantém o guardado)."""
        return replace(
            self._cfg, url=self.url.text().strip(), kind=self.kind.currentData(),
            email=self.email.text().strip(), token=self.token.text().strip() or self._cfg.token,
            jql=" ".join(self.jql.toPlainText().split()) or DEFAULT_JQL, group=" ".join(self.group.text().split()))

    def _update_kind_hint(self, *_):
        cfg = self.config()
        cloud = cfg.is_cloud()
        self.email.setEnabled(cloud)
        if cloud:
            txt = ("Jira Cloud: use um API token (id.atlassian.com → Segurança → Tokens de API) "
                   "junto com o seu e-mail.")
        else:
            txt = "Data Center / Server: use um Personal Access Token (Perfil → Tokens de acesso pessoal)."
        if cfg.base.startswith("http://"):
            txt += "  Atenção: http:// manda o token sem criptografia."
        self.kind_hint.setText(txt)

    def _show(self, text: str, ok: bool):
        self.result.setObjectName("ok" if ok else "error")
        self.result.style().unpolish(self.result)
        self.result.style().polish(self.result)
        self.result.setText(text)
        self.result.show()

    def _test(self):
        cfg = self.config()
        problem = cfg.problem()
        if problem:
            self._show(problem, False)
            return
        if self._runner.start("test", lambda: JiraClient(cfg).myself()):
            self.test_btn.setEnabled(False)
            self._show("Testando…", True)

    def _tested(self, _job, name, error):
        self._runner.release()
        self.test_btn.setEnabled(True)
        if error:
            self._show(error, False)
        else:
            self._show(f"Conectado como {name}.", True)

    def _save(self):
        cfg = self.config()
        problem = cfg.problem() if cfg.url or cfg.token else None  # tudo vazio = desligar
        if problem:
            self._show(problem, False)
            return
        self._cfg = cfg
        self.accept()

    def result_config(self) -> JiraConfig:
        return self._cfg
