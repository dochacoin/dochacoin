# SPDX-License-Identifier: GPL-3.0-or-later
"""Paymaster administration and sponsorship approval."""

import argparse
import json
import sqlite3
import sys
from dataclasses import asdict, replace

from aa import UserOperation
from paymaster import Paymaster
from smart_rpc import RpcController
from sponsor_policy import Policy


def add_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser("paymaster", help="Administer the AA v0.2 sponsor deposit")
    parser.add_argument("--rpc", default="http://127.0.0.1:8545")
    parser.add_argument("--data-dir", default=argparse.SUPPRESS)
    subs = parser.add_subparsers(dest="operation", required=True)
    subs.add_parser("deploy", help="Compile and deploy for the local sponsor key")
    for name in ("deposit", "withdraw", "info"):
        action = subs.add_parser(name)
        action.add_argument("entry_point")
        if name != "info":
            action.add_argument("amount", type=int, help="Amount in nanodoch")
        else:
            action.add_argument("--account", default="", help="Account for usage details")
    policy = subs.add_parser("policy", help="Read or replace automatic sponsorship settings")
    policy.add_argument("entry_point")
    group = policy.add_mutually_exclusive_group()
    group.add_argument("--settings", help="Complete policy as JSON")
    group.add_argument("--disable", action="store_true", help="Stop automatic signing")
    grant = subs.add_parser("sponsor", help="Review a wallet operation and sign a grant")
    grant.add_argument("entry_point")
    grant.add_argument("bundler", help="Bundler wallet address")
    grant.add_argument("account")
    grant.add_argument("domain", help="Domain from account info")
    grant.add_argument("body", help="Operation from account prepare")
    grant.add_argument("approvals", nargs="+", help="Signatures from account approve")
    grant.add_argument("--fee", type=int, required=True, help="Exact reimbursement in nanodoch")
    grant.add_argument("--call-gas", type=int, default=500_000)
    grant.add_argument("--blocks", type=int, default=30, help="Grant lifetime in blocks")
    grant.add_argument(
        "--automatic", action="store_true", help="Apply policy with no manual override"
    )
    grant.add_argument("--initial-owner", help="Initial public key for first-free verification")
    grant.add_argument("--salt", help="Deployment salt for first-free verification")


def grant(controller: RpcController, args: argparse.Namespace) -> UserOperation:
    pm = Paymaster(controller)
    request = {
        key: getattr(args, key)
        for key in (
            "account",
            "domain",
            "body",
            "approvals",
            "bundler",
            "fee",
            "call_gas",
            "blocks",
        )
    }
    for key in ("initial_owner", "salt"):
        if getattr(args, key, None):
            request[key] = getattr(args, key)
    auto = args.automatic
    if not auto:
        review = pm.review(args.entry_point, request)
        print(json.dumps(review, indent=2), file=sys.stderr)
        print(
            "Manual override of automatic limits. Authorize this exact fee? [y/N] ",
            end="",
            file=sys.stderr,
        )
        if input().strip().lower() != "y":
            raise ValueError("Sponsorship cancelled")
    return UserOperation.from_dict(pm.issue(args.entry_point, request, automatic=auto))


def run(args: argparse.Namespace, data_dir: str) -> int:
    try:
        controller = RpcController(data_dir, args.rpc)
        pm = Paymaster(controller)
        if args.operation == "deploy":
            print(pm.deploy())
        elif args.operation == "info":
            print(json.dumps(pm.info(args.entry_point, args.account)))
        elif args.operation == "deposit":
            print(pm.deposit(args.entry_point, args.amount))
        elif args.operation == "withdraw":
            print(pm.withdraw(args.entry_point, args.amount))
        elif args.operation == "policy":
            if args.disable:
                pm.save(args.entry_point, replace(pm.policy(args.entry_point), enabled=False))
            elif args.settings:
                settings = json.loads(args.settings)
                if not isinstance(settings, dict) or set(settings) - set(Policy.__annotations__):
                    raise ValueError("Expected a JSON object with valid policy fields")
                pm.save(args.entry_point, Policy(**settings))
            print(json.dumps(asdict(pm.policy(args.entry_point))))
        else:
            print(json.dumps(grant(controller, args).to_dict()))
        return 0
    except (OSError, ValueError, RuntimeError, EOFError, sqlite3.Error) as exc:
        print(f"Paymaster error: {exc}", file=sys.stderr)
        return 1
