"""Página de detalhes da tarefa: título, descrição, prazo, grupo e status. Salva sozinha."""
from __future__ import annotations

import datetime as dt
import time
from typing import TYPE_CHECKING

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QCompleter, QDateEdit, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from ..config import G_BACK, G_DELETE, STATUS_LABEL, STATUSES
from ..dates import make_due, parse_time_field, split_due, time_options
from .theme import dot_icon

if TYPE_CHECKING:
    from .panel import Panel

NO_TIME = "sem hora"


class TimeField(QComboBox):
    """Hora opcional: escolhe na lista ou digita (14, 14h, 14h30, 14:30, 1430). Vazio = sem hora.

    Substitui o QTimeEdit com "00:00 = sem hora", que travava a edição: com o texto especial
    na tela o Qt não aceitava digitação nem setas.
    """

    valueChanged = Signal(object)  # 'HH:MM' | None

    def __init__(self):
        super().__init__()
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.setCompleter(None)  # sem autocompletar "1" -> "10:00" de surpresa
        self.setMaxVisibleItems(12)
        self.addItem(NO_TIME)
        self.addItems(time_options())
        self.lineEdit().setPlaceholderText(NO_TIME)
        self.setToolTip("Hora opcional: escolha na lista ou digite 14, 14h30, 14:30…")
        self.setMinimumContentsLength(8)
        self._value: str | None = None
        self.activated.connect(lambda i: self._commit(self.itemText(i)))
        self.lineEdit().editingFinished.connect(lambda: self._commit(self.currentText()))

    def value(self) -> str | None:
        return self._value

    def set_value(self, value: str | None) -> None:
        """Define sem emitir valueChanged (carregamento)."""
        self._value = value
        self._show()

    def _show(self) -> None:
        text = self._value or NO_TIME
        i = self.findText(text)
        self.blockSignals(True)
        if i >= 0:
            self.setCurrentIndex(i)
        self.setEditText(text)
        self.blockSignals(False)

    def _commit(self, text: str) -> None:
        ok, value = parse_time_field(text)
        if not ok:  # inválido: volta ao valor anterior
            self._show()
            self.lineEdit().selectAll()
            return
        changed = value != self._value
        self._value = value
        self._show()
        if changed:
            self.valueChanged.emit(value)


class DetailPage(QWidget):
    """Edição completa de uma tarefa. Tudo salva sozinho."""

    def __init__(self, panel: "Panel"):
        super().__init__()
        self.panel = panel
        self.store = panel.store
        self.tid: str | None = None
        self._loading = False
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(6)
        back = panel.icon_button(G_BACK, "Voltar (Esc)")
        back.clicked.connect(panel.close_page)
        top.addWidget(back)
        top.addStretch(1)
        segbox = QFrame()
        segbox.setObjectName("segbox")
        sl = QHBoxLayout(segbox)
        sl.setContentsMargins(3, 3, 3, 3)
        sl.setSpacing(2)
        self.status_btns = {}
        for st in STATUSES:
            b = QPushButton(STATUS_LABEL[st])
            b.setObjectName("seg")
            b.setCheckable(True)
            b.setAutoExclusive(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(lambda *_, st=st: self._set_status(st))
            sl.addWidget(b)
            self.status_btns[st] = b
        top.addWidget(segbox)
        delete = panel.icon_button(G_DELETE, "Excluir tarefa")
        delete.clicked.connect(self._delete)
        top.addWidget(delete)
        lay.addLayout(top)

        self.title = QLineEdit()
        self.title.setObjectName("detailTitle")
        self.title.setPlaceholderText("Título")
        self.title.textEdited.connect(self._save_title)
        self.title.editingFinished.connect(self._restore_title_if_empty)
        self.title.returnPressed.connect(lambda: self.notes.setFocus())
        lay.addWidget(self.title)

        # vínculo com o Jira (só aparece em tarefas trazidas de lá)
        self.jira_row = QFrame()
        self.jira_row.setObjectName("chipRow")
        jl = QHBoxLayout(self.jira_row)
        jl.setContentsMargins(0, 0, 0, 0)
        jl.setSpacing(4)
        self.jira_label = QLabel()
        self.jira_label.setObjectName("soft")
        self.jira_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        jl.addWidget(self.jira_label, 1)
        for label, tip, fn in (("Abrir no Jira", "Abre o card no navegador (Ctrl+O na lista)",
                                lambda: self.panel.open_in_jira(self.tid)),
                               ("Atualizar", "Busca o status atual deste card no Jira",
                                self._refresh_jira)):
            b = QPushButton(label)
            b.setObjectName("link")
            b.setToolTip(tip)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(fn)
            jl.addWidget(b)
        self.jira_row.hide()
        lay.addWidget(self.jira_row)

        self.notes = QPlainTextEdit()
        self.notes.setObjectName("notes")
        self.notes.setPlaceholderText("Descrição (opcional)")
        self.notes.setTabChangesFocus(True)
        self.notes.textChanged.connect(self._save_notes)
        lay.addWidget(self.notes, 1)

        # prazo
        self.quick = QCheckBox("Pra já — rápida, resolver o quanto antes")
        self.quick.setToolTip("Fica no topo da lista e mostra há quanto tempo está esperando")
        self.quick.toggled.connect(self._quick_toggled)
        lay.addWidget(self.quick)

        deleg_row = QHBoxLayout()
        deleg_row.setSpacing(8)
        self.delegated = QCheckBox("Delegada")
        self.delegated.setToolTip("Está com outra pessoa: vai pra seção Delegadas e mostra há quanto tempo")
        self.delegated.toggled.connect(self._delegated_toggled)
        self.delegate_to = QLineEdit()
        self.delegate_to.setObjectName("field")
        self.delegate_to.setPlaceholderText("pra quem? (opcional)")
        self.delegate_to.textEdited.connect(self._save_delegate_to)
        deleg_row.addWidget(self.delegated)
        deleg_row.addWidget(self.delegate_to, 1)
        lay.addLayout(deleg_row)

        due_row = QHBoxLayout()
        due_row.setSpacing(6)
        self.due_on = QCheckBox("Prazo")
        self.due_on.toggled.connect(self._due_toggled)
        self.date = QDateEdit()
        self.date.setCalendarPopup(True)
        self.date.setDisplayFormat("ddd, dd/MM/yyyy")
        self.date.dateChanged.connect(self._date_changed)
        self.time = TimeField()
        self.time.valueChanged.connect(self._time_chosen)
        due_row.addWidget(self.due_on)
        due_row.addWidget(self.date, 1)
        due_row.addWidget(self.time)
        lay.addLayout(due_row)

        quick = QHBoxLayout()
        quick.setSpacing(2)
        quick.addSpacing(22)
        for label, days in (("Hoje", 0), ("Amanhã", 1), ("Próx. semana", 7), ("Sem prazo", None)):
            b = QPushButton(label)
            b.setObjectName("link")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(lambda *_, d=days: self._quick_due(d))
            quick.addWidget(b)
        quick.addStretch(1)
        lay.addLayout(quick)

        # grupo
        grp_row = QHBoxLayout()
        grp_row.setSpacing(8)
        lbl = QLabel("Grupo")
        lbl.setObjectName("muted")
        self.group = QComboBox()
        self.group.activated.connect(self._group_chosen)
        grp_row.addWidget(lbl)
        grp_row.addWidget(self.group, 1)
        lay.addLayout(grp_row)

        self.meta = QLabel()
        self.meta.setObjectName("hint")
        lay.addWidget(self.meta)

    # carregar
    def load(self, tid: str) -> bool:
        t = self.store.get(tid)
        if not t:
            return False
        self.tid = tid
        self._loading = True
        self.title.setText(t.text)
        self.notes.setPlainText(t.notes)
        d, tm = split_due(t.due)
        self.due_on.setChecked(d is not None)
        self.date.setDate(QDate(d.year, d.month, d.day) if d else QDate.currentDate())
        self.time.set_value(tm)
        self.status_btns[t.status].setChecked(True)
        self.quick.blockSignals(True)
        self.quick.setChecked(t.quick)
        self.quick.blockSignals(False)
        self.delegated.blockSignals(True)
        self.delegated.setChecked(t.delegated)
        self.delegated.blockSignals(False)
        self.delegate_to.setEnabled(t.delegated)
        self.delegate_to.setText(t.delegated_to)
        completer = QCompleter(self.store.delegate_names(), self.delegate_to)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.delegate_to.setCompleter(completer)
        self.sync_groups()
        meta = f"Criada em {time.strftime('%d/%m/%Y %H:%M', time.localtime(t.created))}"
        if t.delegated and t.delegated_since:
            meta += f"  ·  delegada em {time.strftime('%d/%m %H:%M', time.localtime(t.delegated_since))}"
        if t.done_at:
            meta += f"  ·  feita em {time.strftime('%d/%m %H:%M', time.localtime(t.done_at))}"
        self.meta.setText(meta)
        self.sync_jira()
        self._loading = False
        return True

    def sync_jira(self) -> None:
        t = self.store.get(self.tid)
        if not t or not t.jira_key:
            self.jira_row.hide()
            return
        self.jira_label.setText(f"Jira  {t.jira_key}  ·  {t.jira_status or '?'}")
        tip = t.jira_url
        if t.jira_synced:
            tip += f"\nAtualizado em {time.strftime('%d/%m %H:%M', time.localtime(t.jira_synced))}"
        self.jira_label.setToolTip(tip)
        self.jira_row.show()

    def _refresh_jira(self):
        t = self.store.get(self.tid)
        if t and t.jira_key:
            self.panel.sync_jira([t.jira_key])

    def sync_groups(self) -> None:
        t = self.store.get(self.tid)
        if not t:
            return
        self.group.blockSignals(True)
        self.group.clear()
        self.group.addItem("Sem grupo", "")
        for g in self.store.groups:
            self.group.addItem(dot_icon(g.color), g.name, g.id)
        self.group.addItem("Novo grupo…", "__new__")
        idx = self.group.findData(t.group or "")
        self.group.setCurrentIndex(max(0, idx))
        self.group.blockSignals(False)
        self.status_btns[t.status].setChecked(True)
        self.quick.blockSignals(True)
        self.quick.setChecked(t.quick)
        self.quick.blockSignals(False)
        self.delegated.blockSignals(True)
        self.delegated.setChecked(t.delegated)
        self.delegated.blockSignals(False)
        self.delegate_to.setEnabled(t.delegated)
        self.sync_jira()

    # salvar
    def _save_title(self, text: str):
        if not self._loading and self.tid and text.strip():
            self.store.update_task(self.tid, text=text)

    def _restore_title_if_empty(self):
        t = self.store.get(self.tid)
        if t and not self.title.text().strip():
            self.title.setText(t.text)

    def _save_notes(self):
        if not self._loading and self.tid:
            self.store.update_task(self.tid, notes=self.notes.toPlainText())

    def _current_due(self) -> str | None:
        if not self.due_on.isChecked():
            return None
        q = self.date.date()
        return make_due(dt.date(q.year(), q.month(), q.day()), self.time.value())

    def _save_due(self, *_):
        if not self._loading and self.tid:
            self.store.update_task(self.tid, due=self._current_due())

    def _date_changed(self, *_):
        # mexeu na data: já liga o prazo (sem precisar marcar o checkbox antes)
        if not self._loading and not self.due_on.isChecked():
            self.due_on.setChecked(True)  # salva via _due_toggled
        else:
            self._save_due()

    def _time_chosen(self, value):
        if value is not None and not self.due_on.isChecked():
            self.due_on.setChecked(True)  # salva via _due_toggled
        else:
            self._save_due()

    def _due_toggled(self, on: bool):
        self._save_due()

    def _quick_due(self, days):
        self._loading = True
        if days is None:
            self.due_on.setChecked(False)
        else:
            self.due_on.setChecked(True)
            self.date.setDate(QDate.currentDate().addDays(days))
        self._loading = False
        self._save_due()

    def _group_chosen(self, index: int):
        data = self.group.itemData(index)
        if data == "__new__":
            g = self.panel.ask_new_group()
            if g:
                self.store.update_task(self.tid, group=g.id)
            self.sync_groups()
            return
        self.store.update_task(self.tid, group=data or None)

    def _delegated_toggled(self, on: bool):
        if not self._loading and self.tid:
            self.store.set_delegated(self.tid, on, self.delegate_to.text() if on else None)
            if on:
                self.delegate_to.setFocus()
            else:
                self.delegate_to.clear()

    def _save_delegate_to(self, text: str):
        if not self._loading and self.tid:
            self.store.update_task(self.tid, delegated_to=text)

    def _quick_toggled(self, on: bool):
        if not self._loading and self.tid:
            self.store.set_quick(self.tid, on)

    def _set_status(self, st: str):
        if self.tid:
            self.store.set_status(self.tid, st)

    def _delete(self):
        if self.tid:
            tid = self.tid
            self.panel.close_page()
            self.panel.delete_task(tid)
