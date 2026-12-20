# SPDX-License-Identifier: GPL-3.0-or-later

"""CLI wallet subcommands for headless node."""

from __future__ import annotations

import argparse
import json
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from node import NodeController


def add_wallet_subparser(subparsers: argparse._SubParsersAction) -> None:
    """Add wallet subcommand group to the main parser."""
    wallet = subparsers.add_parser("wallet", help="Wallet operations")
    wallet.add_argument("--data-dir", default=None, help="Wallet data directory")
    wallet_sub = wallet.add_subparsers(dest="wallet_command", required=True)

    # wallet send <to> <amount>
    send = wallet_sub.add_parser("send", help="Transfer funds")
    send.add_argument("to", help="Recipient address (hex with 0x prefix)")
    send.add_argument("amount", help="Amount in nanodoch")

    # wallet deploy <contract.bin>
    deploy = wallet_sub.add_parser("deploy", help="Deploy contract")
    deploy.add_argument("contract", help="Path to contract bytecode file (.bin)")

    # wallet call <address> <calldata>
    call = wallet_sub.add_parser("call", help="Call contract")
    call.add_argument("address", help="Contract address (hex with 0x prefix)")
    call.add_argument("calldata", help="Calldata (hex with 0x prefix)")

    # wallet balance [address]
    balance = wallet_sub.add_parser("balance", help="Check balance")
    balance.add_argument("address", nargs="?", help="Address to check (default: wallet address)")

    # wallet nonce [address]
    nonce = wallet_sub.add_parser("nonce", help="Check nonce")
    nonce.add_argument("address", nargs="?", help="Address to check (default: wallet address)")
    add_account_subparser(wallet_sub)
    import paymaster_cli
    paymaster_cli.add_parser(wallet_sub)
    import native_cli
    native_cli.add_parser(wallet_sub)


def add_account_subparser(wallet_sub: argparse._SubParsersAction) -> None:
    account = wallet_sub.add_parser("account", help="Manage smart accounts via a running node")
    account.add_argument("--rpc", default="http://127.0.0.1:8545", help="Node JSON-RPC URL")
    account.add_argument("--data-dir", default=argparse.SUPPRESS, help="Wallet data directory")
    commands = account.add_subparsers(dest="account_command", required=True)

    commands.add_parser("create", help="Compile and submit a smart account deployment")
    commands.add_parser("list", help="List locally registered smart accounts")
    commands.add_parser("public-key", help="Print your public key for multisig setup")
    for name in ("relay", "simulate", "estimate", "receipt", "status", "bundler-address"):
        action = commands.add_parser(name, help=f"Bundler RPC: {name}")
        action.add_argument("--bundler", default="http://127.0.0.1:8546")
        if name in ("receipt", "status"):
            action.add_argument("hash", help="UserOperation hash")
        elif name != "bundler-address":
            action.add_argument("operation", nargs="?", default="-",
                                help="Signed operation JSON or - to read stdin")
    info = commands.add_parser("info", help="Inspect account and deployment status")
    info.add_argument("address")
    imported = commands.add_parser("import", help="Register an existing smart account")
    imported.add_argument("address")
    imported.add_argument("domain", help="32-byte account domain in hex")

    fund = commands.add_parser("fund", help="Transfer funds from your ordinary wallet")
    fund.add_argument("address")
    fund.add_argument("amount", type=int, help="Amount in nanodoch")
    send = commands.add_parser("send", help="Send funds from a 1-of-N smart account")
    send.add_argument("address")
    send.add_argument("recipient")
    send.add_argument("amount", type=int, help="Amount in nanodoch")

    for name, help_text in (
        ("batch", "Submit a signed batch from a 1-of-N account"),
        ("prepare", "Prepare a batch for collecting multisig approvals"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("address")
        command.add_argument("actions", help="JSON array of actions")
        if name == "batch":
            _add_account_gas(command)

    for name, help_text in (
        ("rotate", "Change owners and threshold of a 1-of-N account"),
        ("prepare-rotation", "Prepare a rotation for collecting multisig approvals"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("address")
        command.add_argument("threshold", type=int)
        command.add_argument("owners", nargs="+", help="32-byte owner public keys in hex")
        if name == "rotate":
            _add_account_gas(command)

    approve = commands.add_parser("approve", help="Review and sign an operation with your key")
    approve.add_argument("address")
    approve.add_argument("body", help="Operation body in hex")
    submit = commands.add_parser("submit", help="Submit an operation with collected approvals")
    submit.add_argument("address")
    submit.add_argument("body", help="Operation body in hex")
    submit.add_argument("approvals", nargs="+", help="96-byte signature blobs in hex")
    for command in (send, submit):
        _add_account_gas(command)


def _add_account_gas(command: argparse.ArgumentParser) -> None:
    command.add_argument("--gas", type=int, default=500_000, help="Outer transaction gas limit")


def parse_wallet_args(argv: list[str]) -> argparse.Namespace:
    """Parse wallet subcommand arguments."""
    parser = argparse.ArgumentParser(prog="dochacoin wallet")
    add_wallet_subparser(parser.add_subparsers(dest="command", required=True))
    return parser.parse_args(argv)


def run_wallet_command(args: argparse.Namespace, data_dir: str) -> int:
    """Execute a wallet subcommand."""
    if args.wallet_command == "account":
        return run_account_command(args, data_dir)
    if args.wallet_command == "paymaster":
        import paymaster_cli
        return paymaster_cli.run(args, data_dir)
    if args.wallet_command == "native":
        import native_cli
        return native_cli.run(args, data_dir)
    from node import NodeController

    controller = NodeController(data_dir, port=0, bootstrap_addrs=[], enable_mdns=False)
    controller.start(offline=True)

    try:
        if args.wallet_command == "send":
            return cmd_wallet_send(controller, args)
        elif args.wallet_command == "deploy":
            return cmd_wallet_deploy(controller, args)
        elif args.wallet_command == "call":
            return cmd_wallet_call(controller, args)
        elif args.wallet_command == "balance":
            return cmd_wallet_balance(controller, args)
        elif args.wallet_command == "nonce":
            return cmd_wallet_nonce(controller, args)
    finally:
        controller.stop()
    return 0


def run_account_command(args: argparse.Namespace, data_dir: str) -> int:
    """Use the live node so submitted transactions remain in its mempool."""
    from smart_rpc import RpcClient, RpcController
    from smart_wallet import SmartWallet

    try:
        if hasattr(args, "bundler"):
            methods = {
                "relay": "sendUserOperation", "simulate": "simulateUserOperation",
                "estimate": "estimateUserOperationGas", "receipt": "getUserOperationReceipt",
                "status": "getUserOperationByHash", "bundler-address": "bundlerAddress",
            }
            params = []
            if hasattr(args, "operation"):
                raw = sys.stdin.read(32769) if args.operation == "-" else args.operation
                if len(raw) > 32768:
                    raise ValueError("Operation JSON too large")
                params.append(json.loads(raw))
            elif hasattr(args, "hash"):
                params.append(args.hash)
            method = "docha_" + methods[args.account_command]
            result = RpcClient(args.bundler).request(method, params)
            print(result if isinstance(result, str) else json.dumps(result))
            return 0
        controller = RpcController(data_dir, args.rpc)
        service = SmartWallet(controller)
        match args.account_command:
            case "create":
                print(service.create())
            case "list":
                for address in service.addresses():
                    print(address)
            case "public-key":
                print(controller.wallet.public_key.hex())
            case "info":
                print(json.dumps(service.info(args.address), indent=2))
            case "import":
                service.import_account(args.address, args.domain)
            case "fund":
                print(service.fund(args.address, args.amount))
            case "send":
                print(service.send(args.address, args.recipient, args.amount, gas=args.gas))
            case "batch":
                print(service.batch(args.address, _account_actions(args.actions), gas=args.gas))
            case "prepare":
                print(service.prepare(args.address, _account_actions(args.actions)))
            case "rotate":
                print(service.rotate(args.address, args.threshold, args.owners, gas=args.gas))
            case "prepare-rotation":
                print(service.prepare_rotation(args.address, args.threshold, args.owners))
            case "approve":
                print(f"Account {args.address}", file=sys.stderr)
                print(json.dumps(service.describe(args.body), indent=2), file=sys.stderr)
                print("Sign this operation? [y/N] ", end="", file=sys.stderr, flush=True)
                confirmation = input()
                if confirmation.strip().lower() != "y":
                    print("Signing cancelled", file=sys.stderr)
                    return 1
                print(service.approve(args.address, args.body))
            case "submit":
                print(service.submit(args.address, args.body, args.approvals, gas=args.gas))
    except (ValueError, OSError, RuntimeError, EOFError) as exc:
        print(f"Smart account error: {exc}", file=sys.stderr)
        return 1
    return 0


def _account_actions(raw: str) -> list[dict]:
    actions = json.loads(raw)
    if not isinstance(actions, list) or any(not isinstance(action, dict) for action in actions):
        raise ValueError("actions must be a JSON array of objects")
    return actions


def cmd_wallet_send(controller: NodeController, args: argparse.Namespace) -> int:
    """Send a transfer transaction."""
    to_hex = args.to[2:] if args.to.startswith("0x") else args.to
    amount = int(args.amount)
    tx_hash = controller.submit_transfer(to_hex, amount)
    print(tx_hash)
    return 0


def cmd_wallet_deploy(controller: NodeController, args: argparse.Namespace) -> int:
    """Deploy a contract."""
    with open(args.contract, "rb") as f:
        bytecode = f.read()
    addr = controller.deploy(bytecode.hex())
    print(addr)
    return 0


def cmd_wallet_call(controller: NodeController, args: argparse.Namespace) -> int:
    """Call a contract."""
    addr_hex = args.address[2:] if args.address.startswith("0x") else args.address
    calldata_hex = args.calldata[2:] if args.calldata.startswith("0x") else args.calldata
    calldata = bytes.fromhex(calldata_hex)
    tx_hash = controller.call(addr_hex, calldata)
    print(tx_hash)
    return 0


def cmd_wallet_balance(controller: NodeController, args: argparse.Namespace) -> int:
    """Check balance."""
    if args.address:
        addr_hex = args.address[2:] if args.address.startswith("0x") else args.address
    else:
        addr_hex = controller.wallet.address.hex()
    balance = controller.balance(addr_hex)
    print(f"{balance} nanodoch ({balance / 1e9} DCH)")
    return 0


def cmd_wallet_nonce(controller: NodeController, args: argparse.Namespace) -> int:
    """Check nonce."""
    if args.address:
        addr_hex = args.address[2:] if args.address.startswith("0x") else args.address
    else:
        addr_hex = controller.wallet.address.hex()
    import chain
    nonce = chain.next_nonce(bytes.fromhex(addr_hex))
    print(nonce)
    return 0


if __name__ == "__main__":
    args = parse_wallet_args(sys.argv[1:])
    # For direct cli.py execution, we'd need a data_dir
    # This is mainly for testing; main.py handles the real entry point
    print("Use: python main.py wallet ...")
