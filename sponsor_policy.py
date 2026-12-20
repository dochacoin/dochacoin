# SPDX-License-Identifier: GPL-3.0-or-later
"""Local policies and durable reservation of signed sponsorship grants."""

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import identity
from aa import UserOperation


def _address(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Expected a hex address")
    address = bytes.fromhex(value.removeprefix("0x"))
    if len(address) != 20:
        raise ValueError("Expected a 20-byte address")
    return address.hex()


def _day() -> str:
    return datetime.now(UTC).date().isoformat()


@dataclass(frozen=True)
class Policy:
    enabled: bool = False
    bundler: str = ""
    whitelist: tuple[str, ...] = ()
    first_free: int = 0
    daily_budget: int = 0
    account_budget: int = 0
    max_fee: int = 0

    def validated(self) -> "Policy":
        if type(self.enabled) is not bool:
            raise ValueError("Expected a boolean enabled flag")
        if not isinstance(self.whitelist, (list, tuple)):
            raise ValueError("Expected an array of account addresses")
        for name, maximum in (
            ("first_free", 2**32 - 1), ("daily_budget", 2**63 - 1),
            ("account_budget", 2**63 - 1), ("max_fee", 10_000_000),
        ):
            value = getattr(self, name)
            if type(value) is not int or not 0 <= value <= maximum:
                raise ValueError(f"Invalid {name}")
        bundler = _address(self.bundler) if self.bundler or self.enabled else ""
        whitelist = tuple(sorted({_address(account) for account in self.whitelist}))
        if self.enabled and not (self.daily_budget and self.account_budget and self.max_fee):
            raise ValueError("Automatic policy requires positive daily, account and fee limits")
        return replace(self, whitelist=whitelist, bundler=bundler)


class PolicyStore:
    """Count issued grants, even if they were never submitted or refunded.

    Unexpired grants reserve their full reimbursement against the deposit, even
    if they have been redeemed already. This conservative accounting avoids
    relying on volatile receipts or forgetting grants when the service restarts.
    """

    def __init__(self, data_dir: str, entry_point: str):
        self.entry_point = _address(entry_point)
        folder = Path(data_dir) / "smart_accounts"
        folder.mkdir(parents=True, exist_ok=True)
        self.path = folder / "sponsorship.sqlite3"
        with closing(sqlite3.connect(self.path, timeout=30)) as conn, conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS policies (
                    entry_point TEXT PRIMARY KEY,
                    settings TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS grants (
                    entry_point TEXT NOT NULL,
                    request_hash TEXT NOT NULL,
                    digest TEXT NOT NULL,
                    account TEXT NOT NULL,
                    nonce INTEGER NOT NULL,
                    day TEXT NOT NULL,
                    valid_until INTEGER NOT NULL,
                    fee INTEGER NOT NULL,
                    operation TEXT NOT NULL,
                    PRIMARY KEY (entry_point, digest)
                );
                CREATE INDEX IF NOT EXISTS grants_account_nonce
                ON grants (entry_point, account, nonce, valid_until);
                CREATE INDEX IF NOT EXISTS grants_daily
                ON grants (entry_point, day, account);
                CREATE INDEX IF NOT EXISTS grants_request
                ON grants (entry_point, request_hash, valid_until);
            """)

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.path, timeout=30)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    def _load(self, conn: sqlite3.Connection) -> Policy:
        row = conn.execute("SELECT settings FROM policies WHERE entry_point = ?",
                           (self.entry_point,)).fetchone()
        return Policy(**json.loads(row[0])).validated() if row else Policy()

    def load(self) -> Policy:
        with closing(sqlite3.connect(self.path, timeout=30)) as conn:
            return self._load(conn)

    def save(self, policy: Policy) -> None:
        settings = json.dumps(asdict(policy.validated()))
        with self._transaction() as conn:
            conn.execute("INSERT OR REPLACE INTO policies VALUES (?, ?)",
                         (self.entry_point, settings))

    def _usage(self, conn: sqlite3.Connection, day: str, account: str) -> dict:
        daily_spent, daily_count = conn.execute(
            "SELECT COALESCE(SUM(fee), 0), COUNT(*) FROM grants "
            "WHERE entry_point = ? AND day = ?", (self.entry_point, day),
        ).fetchone()
        account_spent, account_count = conn.execute(
            "SELECT COALESCE(SUM(fee), 0), COUNT(*) FROM grants "
            "WHERE entry_point = ? AND day = ? AND account = ?",
            (self.entry_point, day, account),
        ).fetchone()
        lifetime_count = conn.execute(
            "SELECT COUNT(*) FROM grants WHERE entry_point = ? AND account = ?",
            (self.entry_point, account),
        ).fetchone()[0]
        return {"day": day, "daily_spent": daily_spent, "daily_count": daily_count,
                "account_spent": account_spent, "account_count": account_count,
                "lifetime_count": lifetime_count}

    def usage(self, account: str = "", *, height: int | None = None) -> dict:
        normalized = _address(account) if account else ""
        with closing(sqlite3.connect(self.path, timeout=30)) as conn, conn:
            conn.execute("BEGIN")
            usage = self._usage(conn, _day(), normalized)
            if height is not None:
                usage["reserved"] = self._reserved(conn, height)
            return usage

    def _reserved(self, conn: sqlite3.Connection, height: int) -> int:
        return conn.execute(
            "SELECT COALESCE(SUM(fee), 0) FROM grants "
            "WHERE entry_point = ? AND valid_until >= ?", (self.entry_point, height),
        ).fetchone()[0]

    @staticmethod
    def _check_policy(policy: Policy, op: UserOperation, usage: dict) -> None:
        if not policy.enabled:
            raise ValueError("Automatic sponsorship is disabled")
        if op.bundler.hex() != policy.bundler:
            raise ValueError("Bundler is not authorized by policy")
        if op.fee > policy.max_fee:
            raise ValueError("Sponsorship fee exceeds policy limit")
        if op.account.hex() not in policy.whitelist and (
            op.nonce >= policy.first_free or usage["lifetime_count"] >= policy.first_free
        ):
            raise ValueError("Account is not eligible for sponsorship")
        if usage["daily_spent"] + op.fee > policy.daily_budget:
            raise ValueError("Daily sponsorship budget exceeded")
        if usage["account_spent"] + op.fee > policy.account_budget:
            raise ValueError("Daily account budget exceeded")

    def issue(self, op: UserOperation, wallet: identity.Wallet, *, automatic: bool,
              height: int, deposit: int, expected_policy: Policy | None = None) -> UserOperation:
        op.unsigned()
        if op.entry_point.hex() != self.entry_point or op.sponsor_key != wallet.public_key:
            raise ValueError("Incorrect EntryPoint or sponsor")
        if type(height) is not int or not op.valid_after <= height <= op.valid_until:
            raise ValueError("Sponsorship grant is outside the current block range")
        if type(deposit) is not int or not 0 <= deposit < 2**256:
            raise ValueError("Invalid sponsor deposit")
        if automatic and op.valid_until - op.valid_after >= 30:
            raise ValueError("Automatic grants may be valid for at most 30 blocks")
        account = op.account.hex()
        request_hash = replace(op, valid_after=1, valid_until=1).digest().hex()
        with self._transaction() as conn:
            policy = self._load(conn)
            if expected_policy is not None and policy != expected_policy:
                raise ValueError("Sponsorship policy changed during validation")
            if automatic and (not policy.enabled or op.bundler.hex() != policy.bundler):
                raise ValueError("Automatic sponsorship is disabled or bundler is unauthorized")
            row = conn.execute(
                "SELECT operation FROM grants WHERE entry_point = ? AND request_hash = ? "
                "AND valid_until >= ? ORDER BY valid_until DESC LIMIT 1",
                (self.entry_point, request_hash, height),
            ).fetchone()
            if row:
                issued = UserOperation.from_dict(json.loads(row[0]))
                if issued.sponsor_key != wallet.public_key:
                    raise ValueError("Grant was authorized by a different sponsor")
                if height < issued.valid_after:
                    raise ValueError("Existing grant becomes valid at a later block")
                if issued.valid_until > op.valid_until:
                    raise ValueError("Existing grant exceeds the requested validity window")
                return issued
            conflict = conn.execute(
                "SELECT 1 FROM grants WHERE entry_point = ? AND account = ? AND nonce = ? "
                "AND valid_until >= ? LIMIT 1",
                (self.entry_point, account, op.nonce, height),
            ).fetchone()
            if conflict:
                raise ValueError("An unexpired grant already reserves this wallet nonce")
            day = _day()
            if automatic:
                self._check_policy(policy, op, self._usage(conn, day, account))
            reserved = self._reserved(conn, height)
            if reserved + op.fee > deposit:
                raise ValueError("Insufficient unreserved sponsor deposit")
            issued = op.sign(wallet)
            conn.execute("INSERT INTO grants VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (
                self.entry_point, request_hash, issued.digest().hex(), account, op.nonce,
                day, op.valid_until, op.fee, json.dumps(issued.to_dict()),
            ))
            return issued
