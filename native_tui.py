# SPDX-License-Identifier: GPL-3.0-or-later
"""Native abstract account operations in Textual."""

import asyncio
import json
import secrets

from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import Button, Checkbox, Input, Label, Static, TextArea

import native_account as aa
from native_cli import _action, _confirmed_account, _hex, _query, _review, _transaction


class NativeAccountPanel(VerticalScroll):
    DEFAULT_CSS = """
    NativeAccountPanel { height: 1fr; padding: 0 1; }
    NativeAccountPanel Label { margin-top: 1; }
    NativeAccountPanel Button { width: 100%; }
    NativeAccountPanel TextArea { height: 6; }
    NativeAccountPanel .native-section { background: $boost; padding: 1; height: auto; }
    """

    def __init__(self, controller):
        super().__init__(id="native-panel")
        self.controller = controller
        self.busy = False
        self.reviewed = None

    def compose(self) -> ComposeResult:
        yield Static("Нативный аккаунт", classes="native-section")
        yield Button("Создать аккаунт", id="native-deploy", variant="primary")
        yield Input(placeholder="Адрес аккаунта", id="native-account")
        yield Button("Обновить состояние", id="native-refresh")
        yield Static("", id="native-info", markup=False)
        yield Input(placeholder="Сумма пополнения (нанодоч)", id="native-amount")
        yield Checkbox("Подтверждаю пополнение", id="native-confirm-fund")
        yield Button("Пополнить", id="native-fund")
        yield Static("Подготовка операции", classes="native-section")
        yield Label("Адрес плательщика комиссии (пусто: сам аккаунт)")
        yield Input(id="native-payer")
        yield Label("Лимит газа")
        yield Input(value="2000000", id="native-gas")
        yield Label("Цена газа (нанодоч)")
        yield Input(value="1", id="native-gas-price")
        yield Label("Действие (JSON)")
        yield Static("transfer, call, rotate, session, revoke, guardians, recover")
        yield TextArea('{"method":"revoke"}', id="native-action")
        yield Button("Подготовить транзакцию", id="native-prepare")
        yield Static("Подтверждение операции", classes="native-section")
        yield Label("Неподписанная транзакция (JSON). Можно вставить полученную транзакцию.")
        yield TextArea("", id="native-transaction")
        yield Button("Проверить транзакцию", id="native-review")
        yield Static("", id="native-preview", markup=False)
        yield Checkbox("Подтверждаю действие и комиссию", id="native-confirm")
        yield Button("Подписать разрешение от имени владельца, сессии или доверенного лица",
                     id="native-approve")
        yield Label("Разрешения (hex), разделённые пробелами или новой строкой")
        yield TextArea("", id="native-approvals")
        yield Button("Подписать комиссию и отправить", id="native-submit", variant="primary")
        yield Static("", id="native-result", markup=False)

    def field(self, name: str) -> Input:
        return self.query_one(f"#native-{name}", Input)

    def text(self, name: str) -> TextArea:
        return self.query_one(f"#native-{name}", TextArea)

    def check(self, name: str) -> Checkbox:
        return self.query_one(f"#native-{name}", Checkbox)

    def show(self, name: str, value: str) -> None:
        self.query_one(f"#native-{name}", Static).update(value)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        action = event.button.id
        if action and action.startswith("native-"):
            event.stop()
            self.start(action)

    def start(self, action: str) -> None:
        if self.busy:
            return
        self.busy = True
        for widget in self.query(Button):
            widget.disabled = True
        self.run_worker(self.perform(action))

    def _deploy(self) -> str:
        address, code = aa.build_account(self.controller.wallet.public_key, secrets.token_bytes(32))
        if self.controller.deploy(code.hex()) != address.hex():
            raise ValueError("Неожиданный адрес развёртывания")
        return address.hex()

    def _info(self, account: str) -> dict:
        account = _confirmed_account(self.controller, account)
        return {
            "address": account,
            "balance": self.controller.balance(account),
            "nonce": self.controller.next_nonce(account),
            "wallet_address": self.controller.wallet.address.hex(),
            "wallet_public_key": self.controller.wallet.public_key.hex(),
            "guardian_count": _query(self.controller, account, 8),
            "guardian_threshold": _query(self.controller, account, 9),
            "session_active": _query(self.controller, account, 10),
        }

    def _fund(self, account: str, amount: int) -> str:
        return self.controller.submit_transfer(_confirmed_account(self.controller, account), amount)

    def _prepare(self, account: str, payer: str, action: str, gas: int, gas_price: int) -> str:
        account = _confirmed_account(self.controller, account)
        tx = aa.unsigned(bytes.fromhex(account), _hex(payer or account),
                         self.controller.next_nonce(account), _action(json.loads(action)),
                         gas, gas_price)
        return json.dumps(tx.to_dict(), indent=2)

    def _submit(self, tx, approvals: str) -> str:
        signed = aa.finalize(tx, [_hex(proof) for proof in approvals.split()],
                             self.controller.wallet)
        return self.controller.submit_signed(signed)

    async def perform(self, action: str) -> None:
        try:
            account = self.field("account").value.strip()
            if action != "native-review" and not await asyncio.to_thread(
                self.controller.native_active
            ):
                raise ValueError("Native AA не активирована")
            if action == "native-deploy":
                address = await asyncio.to_thread(self._deploy)
                self.field("account").value = address
                self.show("result", f"Адрес аккаунта {address}")
            elif action == "native-refresh":
                info = await asyncio.to_thread(self._info, account)
                self.show("info", json.dumps(info, indent=2))
            elif action == "native-fund":
                if not self.check("confirm-fund").value:
                    raise ValueError("Подтвердите пополнение")
                amount = int(self.field("amount").value)
                self.check("confirm-fund").value = False
                txid = await asyncio.to_thread(self._fund, account, amount)
                self.show("result", f"Транзакция {txid}")
            elif action == "native-prepare":
                prepared = await asyncio.to_thread(
                    self._prepare, account, self.field("payer").value.strip(),
                    self.text("action").text, int(self.field("gas").value),
                    int(self.field("gas-price").value),
                )
                self.text("transaction").text = prepared
                self.text("approvals").text = ""
                self.reviewed = None
                self.check("confirm").value = False
                self.show("preview", "")
                self.show("result", "Транзакция подготовлена")
            elif action == "native-review":
                tx = _transaction(self.text("transaction").text)
                self.show("preview", json.dumps(_review(tx), indent=2))
                self.reviewed = tx
                self.check("confirm").value = False
            elif action in ("native-approve", "native-submit"):
                tx = _transaction(self.text("transaction").text)
                if tx != self.reviewed or not self.check("confirm").value:
                    raise ValueError("Проверьте транзакцию и подтвердите её параметры")
                self.check("confirm").value = False
                if action == "native-approve":
                    proof = await asyncio.to_thread(aa.approve, tx, self.controller.wallet)
                    existing = self.text("approvals").text.split()
                    if proof.hex() not in existing:
                        self.text("approvals").text = "\n".join([*existing, proof.hex()])
                    self.show("result", "Разрешение подписано")
                else:
                    txid = await asyncio.to_thread(self._submit, tx, self.text("approvals").text)
                    self.show("result", f"Транзакция {txid}")
        except (ValueError, TypeError, KeyError, OSError, RuntimeError, OverflowError) as exc:
            self.show("result", f"Ошибка. {exc}")
            self.notify(str(exc), severity="error")
        finally:
            for widget in self.query(Button):
                widget.disabled = False
            self.busy = False
