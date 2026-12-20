# SPDX-License-Identifier: GPL-3.0-or-later

"""Textual interface for a Dochacoin node.

The app is a thin shell around :class:`node.NodeController`: it renders
``stats()`` and forwards user actions.  Every controller call is wrapped so a
failing node (broken sync peer, unreadable storage) degrades to a log line
instead of taking the interface down.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import ClassVar

from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import (
    Button,
    Checkbox,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    RichLog,
    Static,
    TabbedContent,
    TabPane,
    TextArea,
)

import logs
from logs import LOG_CAPACITY, LOG_LEVELS, LogEntry, LogStore, format_log_entry
from native_tui import NativeAccountPanel
from paymaster_tui import PaymasterPanel

log = logging.getLogger("dochacoin.tui")

SHORT_HASH = 16
SHORT_ID = 14


def shorten(value: str, width: int = SHORT_HASH) -> str:
    """Clip an identifier to ``width`` and mark the cut with an ellipsis."""
    return value[:width] + ("…" if len(value) > width else "")


def format_stats(stats: dict) -> dict[str, str]:
    """Render controller stats as the strings shown in the header."""
    mining = "вкл" if stats.get("mining") else "выкл"
    if stats.get("mining_pending"):
        mining = "ожидание синхронизации"
    return {
        "height": str(stats.get("height", -1)),
        "tip": shorten(str(stats.get("tip", ""))),
        "mempool": str(stats.get("mempool", 0)),
        "mining": mining,
        "peers": str(len(stats.get("peers") or [])),
        "balance": str(stats.get("balance", 0)),
        "address": str(stats.get("address", "")),
        "peer_id": shorten(str(stats.get("peer_id", "")), SHORT_ID) or "—",
    }


class DochacoinApp(App):
    CSS = """
    Screen { background: $surface; }
    /* The default height of TabbedContent/TabPane is auto, which lets the
       page grow past the footer and overlap the interface. */
    TabbedContent { height: 1fr; }
    TabPane { height: 1fr; }
    #status-line {
        background: $boost;
        color: $text;
        padding: 0 1;
        /* Content-sized: the peer id and address make a fixed height clip
           the balance line.  Wrapping keeps every field visible on narrow
           terminals instead of hiding the tail behind an ellipsis. */
        height: auto;
        min-height: 2;
    }
    #overview-tables { height: 1fr; }
    .table { width: 1fr; height: 1fr; margin: 0 1; }
    #scan-table { height: 1fr; }
    #scan-details { height: auto; padding: 0 1; background: $boost; }
    #scan-count { color: $text-muted; padding: 0 1; }
    #log-filters { height: 3; padding: 0 1; }
    #log-filters Checkbox { width: auto; margin: 0 1 0 0; }
    #logs-view { height: 1fr; border: round $primary; }
    #contracts-form { height: 1fr; }
    #contract-code { height: 1fr; min-height: 5; }
    .field-row { height: 3; }
    .field-row Label { width: 18; padding: 0 1; }
    .field-row Input { width: 1fr; }
    .field-row Button { width: 16; }
    #wallet-address, #wallet-balance { padding: 0 1; }
    #smart-form { height: 1fr; padding: 0 1; }
    #smart-form Label { margin-top: 1; }
    #smart-form Button { width: 100%; }
    #smart-form TextArea { height: 5; }
    #smart-info, #smart-addresses, #smart-result { height: auto; }
    #smart-info, #smart-result { background: $boost; padding: 1; }
    """

    BINDINGS: ClassVar[list[Binding | tuple[str, str] | tuple[str, str, str]]] = [
        ("m", "toggle_mining", "Майнинг"),
        ("t", "show_wallet", "Кошелёк"),
        ("s", "show_scanner", "Сканер"),
        ("d", "show_contracts", "Контракты"),
        ("a", "show_smart_account", "Smart Account"),
        ("p", "show_paymaster", "Paymaster"),
        ("n", "show_native", "Native AA"),
        ("l", "show_logs", "Логи"),
        ("q", "quit", "Выход"),
    ]

    def __init__(self, controller, log_store: LogStore | None = None):
        super().__init__()
        self.controller = controller
        self._transactions: list[dict] | None = None
        self._visible_txs: list[dict] = []
        self._scanning = False
        self._smart_busy = False
        self._smart_reviewed: tuple[str, str] | None = None
        # ``main.py`` builds the store before the node starts so that boot
        # records survive; a bare app (tests) makes its own.
        self.log_store = log_store if log_store is not None else LogStore()
        self._log_rendered = 0     # records painted into the log page so far

    # -- layout ------------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Static("загрузка…", id="status-line")
        with TabbedContent(initial="tab-overview"):
            with TabPane("Обзор", id="tab-overview"), Horizontal(id="overview-tables"):
                yield DataTable(id="peers-table", classes="table")
                yield DataTable(id="blocks-table", classes="table")
                yield DataTable(id="mempool-table", classes="table")
            with TabPane("Кошелёк", id="tab-wallet"):
                yield Static("", id="wallet-address")
                yield Static("", id="wallet-balance")
                with Horizontal(classes="field-row"):
                    yield Label("Получатель")
                    yield Input(placeholder="40 hex-символов", id="tx-receiver")
                with Horizontal(classes="field-row"):
                    yield Label("Сумма")
                    yield Input(placeholder="целое число", id="tx-amount")
                with Horizontal(classes="field-row"):
                    yield Button("Отправить", id="send-tx", variant="primary")
            with TabPane("Контракты", id="tab-contracts"), VerticalScroll(id="contracts-form"):
                yield TextArea("", id="contract-code", language="markdown")
                with Horizontal(classes="field-row"):
                    yield Button("Задеплоить", id="deploy", variant="primary")
                with Horizontal(classes="field-row"):
                    yield Label("Адрес контракта")
                    yield Input(placeholder="40 hex-символов", id="call-address")
                with Horizontal(classes="field-row"):
                    yield Label("Calldata (hex)")
                    yield Input(placeholder="deadbeef", id="call-data")
                with Horizontal(classes="field-row"):
                    yield Label("Газ")
                    yield Input(placeholder="100000", id="call-gas")
                with Horizontal(classes="field-row"):
                    yield Button("Вызвать", id="call", variant="primary")
            with TabPane("Smart Account", id="tab-smart"), VerticalScroll(id="smart-form"):
                yield Static(
                    "Операции исполняются после подтверждения блока. "
                    "Газ оплачивает обычный кошелёк узла.", markup=False
                )
                yield Static("", id="smart-network", markup=False)
                yield Button("Создать Smart Account", id="smart-create", variant="primary")
                yield Static("", id="smart-addresses", markup=False)
                yield Label("Адрес Smart Account")
                yield Input(placeholder="40 hex-символов", id="smart-address")
                yield Button("Обновить список и состояние", id="smart-refresh")
                yield Static("", id="smart-info", markup=False)
                yield Input(placeholder="Домен (64 hex-символа)", id="smart-domain")
                yield Button("Импортировать адрес и домен", id="smart-import")
                yield Label("Пополнение (нанодоч)")
                yield Input(placeholder="1000", id="smart-fund-amount")
                yield Button("Пополнить", id="smart-fund")
                yield Label("Перевод из Smart Account")
                yield Input(placeholder="Адрес получателя (hex)", id="smart-recipient")
                yield Input(placeholder="Сумма (нанодоч)", id="smart-amount")
                yield Input(value="500000", placeholder="Газ", id="smart-gas")
                yield Button("Отправить", id="smart-send", variant="primary")
                yield Label("Смена владельцев")
                yield Input(placeholder="Порог подписей", id="smart-threshold")
                yield Input(placeholder="Публичные ключи через пробел", id="smart-owners")
                yield Checkbox("Подтверждаю новые ключи и порог", id="smart-confirm-rotate")
                yield Button("Сменить владельцев", id="smart-rotate")
                yield Button("Подготовить смену для multisig", id="smart-prepare-rotation")
                yield Label("Пакет действий (JSON)")
                yield Static(
                    'Пример пакета из перевода и вызова\n'
                    '[{"to":"адрес","amount":1},{"to":"адрес","gas":10000,"data":"ff"}]',
                    markup=False,
                )
                yield TextArea("", id="smart-actions")
                yield Button("Исполнить пакет", id="smart-batch")
                yield Button("Подготовить пакет для multisig", id="smart-prepare")
                yield Label("Тело операции multisig (hex)")
                yield TextArea("", id="smart-body")
                yield Button("Проверить содержимое операции", id="smart-describe")
                yield Static("", id="smart-preview", markup=False)
                yield Checkbox("Подтверждаю содержимое операции", id="smart-confirm-body")
                yield Button("Подписать локальным ключом", id="smart-approve")
                yield Label("Подписи операций через пробел (hex)")
                yield TextArea("", id="smart-approvals")
                yield Button("Отправить multisig", id="smart-submit")
                yield Static("", id="smart-result", markup=False)
            with TabPane("Paymaster", id="tab-paymaster"):
                yield PaymasterPanel(self.controller)
            with TabPane("Native AA", id="tab-native"):
                yield NativeAccountPanel(self.controller)
            with TabPane("Сканер", id="tab-scanner"):
                yield Input(placeholder="Поиск по хешу или адресу", id="scan-search")
                yield Static("Загрузка…", id="scan-count")
                yield DataTable(id="scan-table", cursor_type="row", zebra_stripes=True)
                yield Static("", id="scan-details", markup=False)
            with TabPane("Логи", id="tab-logs"):
                with Horizontal(id="log-filters"):
                    for level in LOG_LEVELS:
                        yield Checkbox(level, id=f"level-{level.lower()}",
                                       value=level != "DEBUG")
                yield RichLog(id="logs-view", highlight=False, markup=False,
                              wrap=True, max_lines=LOG_CAPACITY)
        yield Footer()

    def on_mount(self) -> None:
        # Attach, never add blind: ``main.py`` may have already wired the same
        # store, and a second handler would duplicate every record.
        logs.attach_store(self.log_store)
        for table_id, columns in (
            ("peers-table", ("Пир",)),
            ("scan-table", ("Блок", "Статус", "Тип", "Сумма", "От", "Кому / плательщик", "Хеш")),
            ("blocks-table", ("Выс.", "Хеш", "TX", "Майнер")),
            ("mempool-table", ("Хеш", "От", "Кому / плательщик", "Сумма")),
        ):
            table = self.query_one(f"#{table_id}", DataTable)
            table.add_columns(*columns)
        self.refresh_stats()
        self.refresh_logs()
        self.set_interval(0.5, self.refresh_stats)
        self.set_interval(2, self.refresh_scanner)
        self.set_interval(0.25, self.refresh_logs)

    def on_unmount(self) -> None:
        logs.detach_store(self.log_store)

    # -- rendering ---------------------------------------------------------

    def log_error(self, exc: BaseException) -> None:
        self.log_store.add("ERROR", f"{type(exc).__name__}: {exc}")

    def action_show_scanner(self) -> None:
        self.query_one(TabbedContent).active = "tab-scanner"
        self.query_one("#scan-table", DataTable).focus()

    @on(TabbedContent.TabActivated)
    def refresh_scanner(self) -> None:
        if not self.is_running:
            return
        if self.query_one(TabbedContent).active == "tab-scanner" and not self._scanning:
            self._scanning = True
            self.run_worker(self._read_transactions())

    async def _read_transactions(self) -> None:
        try:
            rows = await asyncio.to_thread(self.controller.recent_transactions)
            if rows != self._transactions:
                self._transactions = rows
                self._render_transactions()
        except Exception as exc:
            self.log_error(exc)
            self._transactions = None
            self._render_transactions()
            self.query_one("#scan-count", Static).update("Ошибка чтения. Повтор через 2 секунды")
        finally:
            self._scanning = False

    @on(Input.Changed, "#scan-search")
    def _render_transactions(self) -> None:
        query = self.query_one("#scan-search", Input).value.strip().lower().removeprefix("0x")
        table = self.query_one("#scan-table", DataTable)
        old = table.cursor_row
        selected = self._visible_txs[old]["hash"] if old < len(self._visible_txs) else None
        rows = self._transactions or []
        self._visible_txs = [
            tx for tx in rows if any(query in tx[k] for k in ("hash", "sender", "receiver"))
        ]
        table.clear()
        cursor = 0
        for i, tx in enumerate(self._visible_txs):
            if tx["hash"] == selected:
                cursor = i
            status = {None: "Ожидает", 0: "Успех", 1: "Ошибка"}[tx["status"]]
            kind = ("Перевод", "Деплой", "Вызов", "Native AA")[tx["kind"]]
            table.add_row("—" if tx["height"] is None else str(tx["height"]),
                          status, kind, str(tx["amount"]), shorten(tx["sender"], 8),
                          shorten(tx["receiver"], 8), shorten(tx["hash"], 10))
        table.move_cursor(row=cursor, animate=False)
        self.query_one("#scan-count", Static).update(
            f"Показано {table.row_count} из {len(rows)} · до 100 из мемпула "
            "и 100 из последних 500 блоков"
        )
        self._show_transaction()

    @on(DataTable.RowHighlighted, "#scan-table")
    def _show_transaction(self) -> None:
        row = self.query_one("#scan-table", DataTable).cursor_row
        details = "Нет совпадений" if self._transactions else "Транзакций пока нет"
        if row < len(self._visible_txs):
            tx = self._visible_txs[row]
            receiver_label = "Плательщик комиссии" if tx["kind"] == 3 else "Получатель"
            details = (f"Хеш   {tx['hash']}\n"
                       f"Отправитель {tx['sender']}\n"
                       f"{receiver_label}  {tx['receiver']}\n"
                       f"Сумма {tx['amount']}   Комиссия {tx['fee']}   Nonce {tx['nonce']}")
        self.query_one("#scan-details", Static).update(details)

    # -- log page ----------------------------------------------------------

    def selected_levels(self) -> set[str]:
        levels = set()
        for level in LOG_LEVELS:
            if self.query_one(f"#level-{level.lower()}", Checkbox).value:
                levels.add(level)
        return levels

    def refresh_logs(self) -> None:
        """Copy new records into the log page; safe to call between events."""
        if not self.is_running:  # the page does not exist outside a mounted app
            return
        total, entries = self.log_store.snapshot()
        pending = total - self._log_rendered
        if pending <= 0:
            return
        if pending > len(entries):  # evicted before we painted them: redraw
            self._render_logs(entries, total)
            return
        view = self.query_one("#logs-view", RichLog)
        levels = self.selected_levels()
        for entry in entries[-pending:]:
            if entry.level in levels:
                view.write(format_log_entry(entry))
        self._log_rendered = total

    def _render_logs(self, entries: list[LogEntry], total: int) -> None:
        view = self.query_one("#logs-view", RichLog)
        levels = self.selected_levels()
        view.clear()
        for entry in entries:
            if entry.level in levels:
                view.write(format_log_entry(entry))
        self._log_rendered = total

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if event.checkbox.id and event.checkbox.id.startswith("level-") \
                and self.is_running:
            total, entries = self.log_store.snapshot()
            self._render_logs(entries, total)

    def refresh_stats(self) -> None:
        # App timers can still tick while the panel's HTTP listener shuts down.
        if not self.is_running:
            return
        try:
            stats = self.controller.stats()
        except Exception as exc:
            self.log_error(exc)
            return
        view = format_stats(stats)
        self.query_one("#status-line", Static).update(
            f"высота {view['height']}  ·  вершина {view['tip']}  ·  "
            f"mempool {view['mempool']}  ·  пиров {view['peers']}  ·  "
            f"майнинг {view['mining']}\n"
            f"peer {view['peer_id']}  ·  адрес {view['address']}  ·  "
            f"баланс {view['balance']}"
        )
        self.query_one("#wallet-address", Static).update(f"Адрес: {view['address']}")
        self.query_one("#wallet-balance", Static).update(f"Баланс: {view['balance']}")
        try:
            self._fill_table("#peers-table", [(p,) for p in stats.get("peers") or []])
            self._fill_table("#blocks-table", [
                (b.get("height"), b.get("hash"), b.get("txs"), b.get("miner"))
                for b in stats.get("blocks") or []
            ])
            self._fill_table("#mempool-table", [
                (t.get("hash"), t.get("sender"), t.get("receiver"), t.get("amount"))
                for t in stats.get("mempool_txs") or []
            ])
        except Exception as exc:
            self.log_error(exc)

    def _fill_table(self, selector: str, rows) -> None:
        table = self.query_one(selector, DataTable)
        table.clear()
        for row in rows:
            table.add_row(*[str(cell) for cell in row])

    # -- actions -----------------------------------------------------------

    def action_toggle_mining(self) -> None:
        try:
            if getattr(self.controller, "mining", False):
                self.controller.stop_mining()
            else:
                self.controller.start_mining()
        except Exception as exc:
            self.log_error(exc)
        self.refresh_stats()

    def action_show_wallet(self) -> None:
        self.query_one(TabbedContent).active = "tab-wallet"

    def action_show_contracts(self) -> None:
        self.query_one(TabbedContent).active = "tab-contracts"

    def action_show_smart_account(self) -> None:
        self.query_one(TabbedContent).active = "tab-smart"

    def action_show_paymaster(self) -> None:
        self.query_one(TabbedContent).active = "tab-paymaster"

    def action_show_native(self) -> None:
        self.query_one(TabbedContent).active = "tab-native"

    @on(TabbedContent.TabActivated)
    def refresh_smart_account(self) -> None:
        if self.query_one(TabbedContent).active == "tab-smart":
            self._start_smart_action("smart-refresh")

    def action_show_logs(self) -> None:
        self.query_one(TabbedContent).active = "tab-logs"

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id
        if button_id is None:
            return
        if button_id.startswith("smart-"):
            self._start_smart_action(button_id)
            return
        handler = {
            "send-tx": self._send_transfer,
            "deploy": self._deploy,
            "call": self._call,
        }.get(button_id)
        if handler is not None:
            handler()

    def _smart_input(self, field: str) -> str:
        return self.query_one(f"#smart-{field}", Input).value.strip()

    def _smart_text(self, field: str) -> str:
        return self.query_one(f"#smart-{field}", TextArea).text.strip()

    def _start_smart_action(self, action: str) -> None:
        if self._smart_busy:
            return
        self._smart_busy = True
        for button in self.query("#smart-form Button").results(Button):
            button.disabled = True
        self.run_worker(self._smart_action(action))

    async def _smart_action(self, action: str) -> None:
        result = self.query_one("#smart-result", Static)
        summary = self.query_one("#smart-info", Static)
        address_input = self.query_one("#smart-address", Input)
        try:
            from smart_wallet import SmartWallet

            address = address_input.value.strip()
            service = SmartWallet(self.controller)
            if action == "smart-refresh":
                active, signer = await asyncio.to_thread(service.status)
                network = "Smart Account активен" if active else "Smart Account не активирован"
                self.query_one("#smart-network", Static).update(
                    "\n".join((network, "Публичный ключ узла", signer))
                )
            if action == "smart-create":
                address = await asyncio.to_thread(service.create)
                address_input.value = address
                result.update(f"Деплой отправлен. Адрес {address}")
                self.notify(f"Деплой отправлен. Адрес {address}")
            elif action != "smart-refresh":
                if not address:
                    raise ValueError("Укажите адрес Smart Account")
                gas = self._smart_input("gas")
                if action == "smart-fund":
                    txid = await asyncio.to_thread(
                        service.fund, address, int(self._smart_input("fund-amount"))
                    )
                elif action == "smart-send":
                    txid = await asyncio.to_thread(
                        service.send, address, self._smart_input("recipient"),
                        int(self._smart_input("amount")), int(gas),
                    )
                elif action == "smart-rotate":
                    if not self.query_one("#smart-confirm-rotate", Checkbox).value:
                        raise ValueError("Подтвердите ключи и порог перед сменой владельцев")
                    txid = await asyncio.to_thread(
                        service.rotate, address, int(self._smart_input("threshold")),
                        self._smart_input("owners").split(), int(gas),
                    )
                    self.query_one("#smart-confirm-rotate", Checkbox).value = False
                elif action == "smart-batch":
                    txid = await asyncio.to_thread(
                        service.batch, address, json.loads(self._smart_text("actions")), int(gas),
                    )
                elif action in ("smart-prepare", "smart-prepare-rotation"):
                    if action == "smart-prepare":
                        body = await asyncio.to_thread(
                            service.prepare, address, json.loads(self._smart_text("actions"))
                        )
                    else:
                        body = await asyncio.to_thread(
                            service.prepare_rotation, address,
                            int(self._smart_input("threshold")), self._smart_input("owners").split()
                        )
                    self.query_one("#smart-body", TextArea).text = body
                    self.query_one("#smart-approvals", TextArea).text = ""
                    self.query_one("#smart-confirm-body", Checkbox).value = False
                    self._smart_reviewed = None
                    self.notify("Тело операции готово для проверки и подписания")
                    txid = None
                elif action == "smart-import":
                    await asyncio.to_thread(service.import_account, address,
                                            self._smart_input("domain"))
                    txid = None
                    result.update("Smart Account импортирован")
                elif action == "smart-describe":
                    body = self._smart_text("body")
                    described = await asyncio.to_thread(service.describe, body)
                    self.query_one("#smart-preview", Static).update(
                        f"Smart Account {address}\n"
                        + json.dumps(described, ensure_ascii=False, indent=2)
                    )
                    self._smart_reviewed = (address, body)
                    self.query_one("#smart-confirm-body", Checkbox).value = False
                    txid = None
                elif action == "smart-approve":
                    body = self._smart_text("body")
                    if (self._smart_reviewed != (address, body)
                            or not self.query_one("#smart-confirm-body", Checkbox).value):
                        raise ValueError("Проверьте и подтвердите содержимое операции")
                    approval = await asyncio.to_thread(
                        service.approve, address, body
                    )
                    self.query_one("#smart-approvals", TextArea).text = approval
                    txid = None
                    result.update("Подпись получена. Передайте её остальным участникам.")
                    self.query_one("#smart-confirm-body", Checkbox).value = False
                elif action == "smart-submit":
                    txid = await asyncio.to_thread(
                        service.submit, address, self._smart_text("body"),
                        self._smart_text("approvals").split(), int(gas),
                    )
                else:
                    raise ValueError("Неизвестное действие Smart Account")
                if txid is not None:
                    result.update(f"Транзакция отправлена. Хеш {txid}")
                    self.notify(f"Транзакция отправлена. Хеш {txid}")
                    self._log_line(f"Smart Account: транзакция отправлена: {txid}")

            addresses = await asyncio.to_thread(service.addresses)
            self.query_one("#smart-addresses", Static).update(
                "Сохранённые адреса\n" + ("\n".join(addresses) if addresses else "Нет")
            )
            if not address and addresses:
                address = addresses[0]
                address_input.value = address
            if address:
                try:
                    info = await asyncio.to_thread(service.info, address)
                except Exception as exc:
                    summary.update(f"Состояние недоступно. {exc}")
                else:
                    labels = {
                        "balance": "Баланс (нанодоч)", "nonce": "Nonce", "threshold": "Порог",
                        "owners": "Владельцев", "domain": "Домен", "address": "Адрес",
                    }
                    status = "Контракт подтверждён" if info.get("deployed") else "Ожидает деплоя"
                    summary.update(status + "\n" + "\n".join(
                        f"{label}  {info[key]}" for key, label in labels.items()
                        if info.get(key) is not None
                    ))
            else:
                summary.update("Выберите адрес или создайте Smart Account")
        except Exception as exc:
            self.log_error(exc)
            result.update(f"Ошибка. {exc}")
            self.notify(str(exc), severity="error")
        finally:
            for button in self.query("#smart-form Button").results(Button):
                button.disabled = False
            self._smart_busy = False

    def _send_transfer(self) -> None:
        receiver = self.query_one("#tx-receiver", Input).value.strip()
        raw_amount = self.query_one("#tx-amount", Input).value.strip()
        try:
            amount = int(raw_amount)
            tx_hash = self.controller.submit_transfer(receiver, amount)
        except Exception as exc:
            self.log_error(exc)
            return
        self._log_line(f"транзакция отправлена: {tx_hash}")
        self.query_one("#tx-amount", Input).value = ""

    def _deploy(self) -> None:
        code = self.query_one("#contract-code", TextArea).text.strip()
        try:
            address = self.controller.deploy(code)
        except Exception as exc:
            self.log_error(exc)
            return
        self._log_line(f"контракт задеплоен: {address}")

    def _call(self) -> None:
        address = self.query_one("#call-address", Input).value.strip()
        raw_calldata = self.query_one("#call-data", Input).value.strip()
        raw_gas = self.query_one("#call-gas", Input).value.strip() or "100000"
        try:
            calldata = bytes.fromhex("".join(raw_calldata.split()))
            tx_hash = self.controller.call(address, calldata, int(raw_gas))
        except Exception as exc:
            self.log_error(exc)
            return
        self._log_line(f"вызов отправлен: {tx_hash}")

    def _log_line(self, line: str) -> None:
        self.log_store.add("INFO", line)
        self.refresh_logs()
        self.refresh_stats()
