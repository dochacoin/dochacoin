# SPDX-License-Identifier: GPL-3.0-or-later
"""CLI for native protocol-level account abstraction."""

import argparse
import json
import secrets
import sys

import chain
import native_account as aa
import smartcontract
from smart_rpc import RpcController


def add_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser("native", help="Native abstract account operations")
    parser.add_argument("--rpc", default="http://127.0.0.1:8545")
    parser.add_argument("--data-dir", default=argparse.SUPPRESS)
    subs = parser.add_subparsers(dest="operation", required=True)
    deploy = subs.add_parser("deploy", help="Deploy a native account with your public key")
    deploy.add_argument("--salt", help="Optional 32-byte salt in hex")
    subs.add_parser("public-key", help="Print local public key")
    info = subs.add_parser("info", help="Get native balance and nonce")
    info.add_argument("account")
    fund = subs.add_parser("fund", help="Fund the native account from your local wallet")
    fund.add_argument("account")
    fund.add_argument("amount", type=int)
    prepare = subs.add_parser("prepare", help="Prepare a transaction for separate approvals")
    prepare.add_argument("account")
    prepare.add_argument("payer", help="Fee payer address, or the native account itself")
    prepare.add_argument("action", help="JSON object describing the native action")
    prepare.add_argument("--gas", type=int, default=2_000_000)
    prepare.add_argument("--gas-price", type=int, default=1)
    review = subs.add_parser("review", help="Review an unsigned native transaction")
    review.add_argument("transaction")
    approve = subs.add_parser("approve", help="Approve an unsigned native transaction")
    approve.add_argument("transaction")
    for name, help_text in (
        ("submit", "Approve fees and submit with collected signatures"),
        ("simulate", "Send a signed operation to a trusted node for read-only simulation"),
    ):
        action = subs.add_parser(name, help=help_text)
        action.add_argument("transaction")
        action.add_argument("approvals", nargs="+")


def _hex(value: str) -> bytes:
    if not isinstance(value, str):
        raise ValueError("Expected hex string")
    return bytes.fromhex(value.removeprefix("0x"))


def _action(obj: dict) -> bytes:
    if not isinstance(obj, dict):
        raise ValueError("Expected an action object")
    method = obj.get("method")
    if method == "transfer":
        return aa.transfer(_hex(obj["target"]), obj["amount"])
    if method == "call":
        return aa.call(_hex(obj["target"]), obj["gas"], _hex(obj.get("data", "")))
    if method == "rotate":
        return aa.rotate(_hex(obj["owner"]))
    if method == "recover":
        return aa.recover(_hex(obj["owner"]))
    if method == "session":
        return aa.session(_hex(obj["key"]), _hex(obj["target"]), _hex(obj["selector"]),
                          obj["valid_until"], obj["max_call_gas"])
    if method == "revoke":
        return aa.revoke()
    if method == "guardians":
        return aa.guardians(obj["threshold"], [_hex(key) for key in obj["keys"]])
    raise ValueError("Unsupported native action")


def _transaction(raw: str) -> chain.Transaction:
    obj = json.loads(raw)
    if not isinstance(obj, dict):
        raise ValueError("Expected unsigned transaction object")
    tx = chain.Transaction.from_dict(obj)
    if obj != tx.to_dict() or tx != aa.unsigned(
        tx.sender, tx.receiver, tx.nonce, tx.data, tx.gas, tx.gas_price
    ):
        raise ValueError("Expected canonical unsigned native transaction")
    return tx


def _review(tx: chain.Transaction) -> dict:
    return {"account": tx.sender.hex(), "payer": tx.receiver.hex(), "nonce": tx.nonce,
            "gas": tx.gas, "gas_price": tx.gas_price, "fee": chain.tx_fee(tx),
            "action": aa.describe_action(tx.data), "digest": chain.native_digest(tx).hex()}


def _confirm(tx: chain.Transaction, message: str) -> None:
    print(json.dumps(_review(tx), indent=2), file=sys.stderr)
    print(message + " [y/N] ", file=sys.stderr, end="", flush=True)
    if input().strip().lower() != "y":
        raise ValueError("Signing cancelled")


def _confirmed_account(controller: RpcController, value: str) -> str:
    address = _hex(value)
    if len(address) != 20:
        raise ValueError("Expected a 20-byte native account address")
    code = controller.aa_code(address.hex())
    if (not code or not code.endswith(chain.NATIVE_ACCOUNT_MARKER)
            or smartcontract.contract_address(code) != address):
        raise ValueError("Expected confirmed native account deployment")
    return address.hex()


def _query(controller: RpcController, account: str, method: int) -> int | None:
    result = controller.aa_simulate(account, bytes([method]), 500_000)
    return int.from_bytes(result, "big") if result else None


def run(args: argparse.Namespace, data_dir: str) -> int:
    try:
        if args.operation == "review":
            print(json.dumps(_review(_transaction(args.transaction)), indent=2))
            return 0
        controller = RpcController(data_dir, args.rpc)
        if args.operation == "public-key":
            print(controller.wallet.public_key.hex())
            return 0
        if not controller.native_active():
            raise ValueError("Native AA is not active")
        if args.operation == "deploy":
            salt = _hex(args.salt) if args.salt is not None else secrets.token_bytes(32)
            address, code = aa.build_account(controller.wallet.public_key, salt)
            if controller.deploy(code.hex()) != address.hex():
                raise ValueError("Deployment returned an unexpected address")
            print(address.hex())
        elif args.operation == "info":
            account = _confirmed_account(controller, args.account)
            print(json.dumps({"account": account, "balance": controller.balance(account),
                              "nonce": controller.next_nonce(account),
                              "guardian_count": _query(controller, account, 8),
                              "guardian_threshold": _query(controller, account, 9),
                              "session_active": _query(controller, account, 10)}))
        elif args.operation == "fund":
            print(controller.submit_transfer(
                _confirmed_account(controller, args.account), args.amount
            ))
        elif args.operation == "prepare":
            account = _confirmed_account(controller, args.account)
            payer = _hex(args.payer)
            tx = aa.unsigned(bytes.fromhex(account), payer, controller.next_nonce(account),
                             _action(json.loads(args.action)), args.gas, args.gas_price)
            print(json.dumps(tx.to_dict()))
        elif args.operation == "approve":
            tx = _transaction(args.transaction)
            _confirm(tx, "Authorize this account operation")
            print(aa.approve(tx, controller.wallet).hex())
        elif args.operation in ("submit", "simulate"):
            tx = _transaction(args.transaction)
            simulate = args.operation == "simulate"
            _confirm(tx, "Send a valid signed transaction to this trusted RPC for simulation"
                     if simulate else "Authorize this fee and submit the transaction")
            signed = aa.finalize(tx, [_hex(blob) for blob in args.approvals], controller.wallet)
            if simulate:
                print(json.dumps(controller.simulate_native(signed)))
            else:
                print(controller.submit_signed(signed))
        return 0
    except (ValueError, TypeError, KeyError, OverflowError, OSError, RuntimeError, EOFError) as exc:
        print(f"Native account error: {exc}", file=sys.stderr)
        return 1
