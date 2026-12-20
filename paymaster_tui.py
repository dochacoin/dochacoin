# SPDX-License-Identifier: GPL-3.0-or-later
"""Paymaster administration and sponsored operations in the Textual interface."""

# Russian UI strings naturally include Cyrillic characters.
# ruff: noqa: RUF001
from __future__ import annotations

import asyncio
import json
from dataclasses import asdict

from aiohttp import web
from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import Button, Checkbox, Input, Label, Static, TextArea


class PaymasterPanel(VerticalScroll):
    DEFAULT_CSS = """
    PaymasterPanel { height: 1fr; padding: 0 1; }
    PaymasterPanel Label { margin-top: 1; }
    PaymasterPanel Button { width: 100%; }
    PaymasterPanel TextArea { height: 6; }
    PaymasterPanel .pm-section { background: $boost; padding: 1; height: auto; }
    """

    def __init__(self, controller):
        super().__init__(id="paymaster-panel")
        self.controller = controller
        self.busy = False
        self.runner: web.AppRunner | None = None
        self.reviewed: tuple[str, dict] | None = None

    def compose(self) -> ComposeResult:
        yield Static("Paymaster · депозит и состояние", classes="pm-section")
        yield Input(placeholder="Адрес EntryPoint", id="pm-entry")
        yield Button("Развернуть Paymaster", id="pm-deploy", variant="primary")
        yield Input(placeholder="Smart Account для статистики (необязательно)", id="pm-stat")
        yield Button("Обновить состояние", id="pm-refresh")
        yield Static("", id="pm-info", markup=False)
        yield Input(placeholder="Сумма (нанодоч)", id="pm-amount")
        yield Checkbox("Подтверждаю сумму операции с депозитом", id="pm-confirm-money")
        yield Button("Пополнить депозит", id="pm-deposit")
        yield Button("Вывести депозит", id="pm-withdraw")
        yield Static("Автоматические политики", classes="pm-section")
        yield Static("Доступ по whitelist или первым N операциям. "
                     "Дневные лимиты учитывают выданные гранты (UTC).")
        yield Checkbox("Включить автоматическое спонсирование", id="pm-enabled")
        yield Label("Доверенный Bundler")
        yield Input(placeholder="Адрес (40 hex)", id="pm-bundler")
        yield Label("Whitelist (адреса через пробел или новую строку)")
        yield TextArea("", id="pm-whitelist")
        yield Label("Количество первых бесплатных операций")
        yield Input(value="0", id="pm-first-free")
        yield Label("Лимиты комиссии (нанодоч)")
        yield Label("Общий дневной лимит")
        yield Input(value="0", id="pm-daily")
        yield Label("Дневной лимит аккаунта")
        yield Input(value="0", id="pm-account-budget")
        yield Label("Максимальная комиссия операции")
        yield Input(value="0", id="pm-max-fee")
        yield Button("Загрузить правила", id="pm-load")
        yield Checkbox("Подтверждаю правила расходования депозита", id="pm-confirm-policy")
        yield Button("Сохранить правила", id="pm-save")
        yield Static("", id="pm-policy-summary", markup=False)
        yield Static("Сервис автоматической выдачи", classes="pm-section")
        yield Static("Запускается только на этом компьютере. Действуют сохранённые правила.")
        yield Static("Остановлен", id="pm-listener", markup=False)
        yield Button("Запустить на 127.0.0.1:8547", id="pm-listen")
        yield Button("Остановить сервис", id="pm-stop")
        yield Static("Спонсирование операции", classes="pm-section")
        yield Static("Вставьте JSON запроса или перенесите подготовленные данные из Smart Account.")
        yield Button("Перенести данные из Smart Account", id="pm-copy")
        yield TextArea("", id="pm-request")
        yield Button("Проверить запрос (ручной режим)", id="pm-review")
        yield Static("", id="pm-preview", markup=False)
        yield Static("Ручная подпись может превысить лимиты автоматического спонсирования.")
        yield Checkbox("Подтверждаю параметры и комиссию", id="pm-confirm-issue")
        yield Button("Подписать вручную", id="pm-issue")
        yield Button("Подписать по автоматической политике", id="pm-auto")
        yield Input(value="http://127.0.0.1:8547", id="pm-sponsor-url")
        yield Button("Запросить спонсирование у удалённого Paymaster", id="pm-remote")
        yield Label("Подписанный UserOperation (JSON)")
        yield TextArea("", id="pm-signed")
        yield Input(value="http://127.0.0.1:8546", id="pm-url")
        yield Button("Отправить через Bundler", id="pm-relay", variant="primary")
        yield Static("", id="pm-result", markup=False)

    def field(self, name: str) -> Input:
        return self.query_one(f"#pm-{name}", Input)

    async def listen(self, pm, entry: str, port: int = 8547) -> None:
        from sponsor_server import create_app

        if self.runner is not None:
            raise ValueError("Остановите запущенный сервис перед сменой адреса")
        if not (await asyncio.to_thread(pm.policy, entry)).enabled:
            raise ValueError("Сначала сохраните включённые правила")
        runner = web.AppRunner(create_app(pm, entry))
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", port).start()
        except BaseException:
            await runner.cleanup()
            raise
        self.runner = runner
        self.show("listener", f"127.0.0.1:{runner.addresses[0][1]} · {entry}")

    async def stop_listener(self) -> None:
        if self.runner is not None:
            await self.runner.cleanup()
            self.runner = None

    async def on_unmount(self) -> None:
        await self.stop_listener()

    def display_info(self, info: dict) -> None:
        usage = info.get("usage", {})
        lines = [
            "AA v0.2 активна" if info["active"] else "AA v0.2 отключена",
            "Контракт подтверждён" if info.get("deployed") else "Контракт не найден",
            f"Баланс депозита  {info['balance']} нанодоч",
            f"Резерв действующих разрешений  {usage.get('reserved', 0)}",
            f"За {usage.get('day', '')} UTC выдано  {usage.get('daily_count', 0)}",
            f"Сумма за сутки  {usage.get('daily_spent', 0)} нанодоч",
        ]
        if self.field("stat").value.strip():
            lines.extend([
                f"На адрес за сутки  {usage.get('account_spent', 0)} нанодоч",
                f"Всего разрешений для адреса  {usage.get('lifetime_count', 0)}",
            ])
        self.show("info", "\n".join(lines))

    def text(self, name: str) -> TextArea:
        return self.query_one(f"#pm-{name}", TextArea)

    def check(self, name: str) -> Checkbox:
        return self.query_one(f"#pm-{name}", Checkbox)

    def show(self, name: str, value) -> None:
        self.query_one(f"#pm-{name}", Static).update(
            value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
        )
        if name == "result" and isinstance(value, str) and not value.startswith("Ошибка"):
            self.notify(value)

    def request(self) -> dict:
        value = json.loads(self.text("request").text)
        if not isinstance(value, dict):
            raise ValueError("Ожидается объект JSON")
        return value

    def policy(self):
        from sponsor_policy import Policy

        return Policy(
            enabled=self.check("enabled").value,
            bundler=self.field("bundler").value.strip(),
            whitelist=tuple(self.text("whitelist").text.split()),
            first_free=int(self.field("first-free").value),
            daily_budget=int(self.field("daily").value),
            account_budget=int(self.field("account-budget").value),
            max_fee=int(self.field("max-fee").value),
        )

    def display_policy(self, policy) -> None:
        self.check("enabled").value = policy.enabled
        self.field("bundler").value = policy.bundler
        self.text("whitelist").text = "\n".join(policy.whitelist)
        for field, attr in (("first-free", "first_free"), ("daily", "daily_budget"),
                            ("account-budget", "account_budget"), ("max-fee", "max_fee")):
            self.field(field).value = str(getattr(policy, attr))
        self.check("confirm-policy").value = False
        self.show("policy-summary", asdict(policy))

    async def copy_request(self) -> None:
        from smart_wallet import SmartWallet

        address = self.app.query_one("#smart-address", Input).value.strip()
        info = await asyncio.to_thread(SmartWallet(self.controller).info, address)
        body = self.app.query_one("#smart-body", TextArea).text.strip()
        approvals = self.app.query_one("#smart-approvals", TextArea).text.split()
        if not body or not approvals:
            raise ValueError("Подготовьте тело операции и подписи в Smart Account")
        self.text("request").text = json.dumps({
            "account": address, "domain": info["domain"], "body": body,
            "approvals": approvals, "bundler": self.field("bundler").value.strip(),
            "fee": 1000000, "call_gas": 500000, "blocks": 30,
        }, indent=2)
        self.reviewed = None
        self.check("confirm-issue").value = False

    def on_button_pressed(self, event: Button.Pressed) -> None:
        action = event.button.id
        if action and action.startswith("pm-"):
            event.stop()
            self.start(action)

    def start(self, action: str) -> None:
        if self.busy:
            return
        self.busy = True
        for widget in self.query(Button):
            widget.disabled = True
        self.run_worker(self.perform(action))

    async def perform(self, action: str) -> None:
        try:
            from paymaster import Paymaster

            pm = Paymaster(self.controller)
            entry = self.field("entry").value.strip()
            if action == "pm-stop":
                await self.stop_listener()
                self.show("listener", "Остановлен")
                return
            if action == "pm-copy":
                await self.copy_request()
                self.show("result", "Запрос подготовлен. Проверьте параметры.")
                return
            if action == "pm-deploy":
                entry = await asyncio.to_thread(pm.deploy)
                self.field("entry").value = entry
                self.show("result", f"Деплой отправлен. Адрес {entry}")
                return
            if action == "pm-relay":
                signed = json.loads(self.text("signed").text)
                tx = await asyncio.to_thread(pm.relay, signed, self.field("url").value.strip())
                self.show("result", f"Хеш UserOperation {tx}")
                return
            if not entry:
                raise ValueError("Укажите адрес EntryPoint")
            if action == "pm-listen":
                await self.listen(pm, entry)
            elif action == "pm-refresh":
                account = self.field("stat").value.strip()
                self.display_info(await asyncio.to_thread(pm.info, entry, account))
            elif action in ("pm-deposit", "pm-withdraw"):
                if not self.check("confirm-money").value:
                    raise ValueError("Подтвердите сумму и операцию")
                amount = int(self.field("amount").value)
                method = pm.deposit if action == "pm-deposit" else pm.withdraw
                tx = await asyncio.to_thread(method, entry, amount)
                self.check("confirm-money").value = False
                self.show("result", f"Транзакция отправлена. Хеш {tx}")
            elif action == "pm-load":
                self.display_policy(await asyncio.to_thread(pm.policy, entry))
            elif action == "pm-save":
                if not self.check("confirm-policy").value:
                    raise ValueError("Подтвердите правила перед сохранением")
                policy = self.policy()
                await asyncio.to_thread(pm.save, entry, policy)
                self.display_policy(policy)
                self.show("result", "Правила сохранены")
            elif action == "pm-review":
                request = self.request()
                self.show("preview", await asyncio.to_thread(pm.review, entry, request))
                self.reviewed = (entry, request)
                self.check("confirm-issue").value = False
            elif action in ("pm-issue", "pm-auto"):
                request = self.request()
                automatic = action == "pm-auto"
                if not automatic and (self.reviewed != (entry, request)
                                      or not self.check("confirm-issue").value):
                    raise ValueError("Проверьте запрос и подтвердите параметры")
                operation = await asyncio.to_thread(
                    pm.issue, entry, request, automatic=automatic
                )
                self.text("signed").text = json.dumps(operation, indent=2)
                self.reviewed = None
                self.check("confirm-issue").value = False
                self.show("result", "Разрешение выдано. Готово к отправке через Bundler.")
            elif action == "pm-remote":
                operation = await asyncio.to_thread(
                    pm.request_sponsorship, entry, self.request(),
                    self.field("sponsor-url").value.strip(),
                )
                self.text("signed").text = json.dumps(operation, indent=2)
                self.show("result", "Получено разрешение. Проверьте его перед отправкой.")
        except Exception as exc:
            self.show("result", f"Ошибка. {exc}")
            self.notify(str(exc), severity="error")
        finally:
            for widget in self.query(Button):
                widget.disabled = False
            self.busy = False
