#!/usr/bin/env python3
"""
IBM Cloud Bare Metal Pricing CLI
=================================
Usage examples:

  # Single profile (provide plan name directly)
  python main.py \
    --plan bx2-metal-96x384 \
    --region us-south \
    --session-file session.json

  # Single profile with explicit account flags
  python main.py \
    --plan bx2-metal-96x384 \
    --region us-south \
    --bss-account b75a64ab8dd94659a6d40eefc1229198 \
    --account-context "a:b75a64ab8dd94659a6d40eefc1229198" \
    --country USA

  # Auto-select profile via Playwright (vCPU + RAM filters)
  python main.py \
    --vcpu 24 --ram 96 \
    --region eu-de \
    --session-file session.json \
    --use-playwright

  # Range input + SAP
  python main.py \
    --vcpu 64-96 --ram 384-1536 \
    --region in-che --sap \
    --session-file session.json \
    --use-playwright

  # Bulk from JSON file
  python main.py --bulk configs.json --session-file session.json

  # Auto-capture session (opens browser window, saves session.json)
  python main.py --capture-session
"""

import argparse
import json
import logging
from pathlib import Path

from ibm_pricing_engine import (
    AccountConfig,
    PricingRequest,
    capture_session,
    export_csv,
    export_json,
    fetch_bm_price,
    fetch_bulk,
    select_profile,
)

logger = logging.getLogger("ibm.pricing.cli")


# ──────────────────────────────────────────────────────────────────────────────
# Argument parser
# ──────────────────────────────────────────────────────────────────────────────
def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="IBM Cloud Bare Metal Pricing (GraphQL + Playwright)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    # Profile / filter
    p.add_argument("--plan",      help="Bare-metal plan name (e.g. bx2-metal-96x384)")
    p.add_argument("--vcpu",      help="vCPU count or range (e.g. 24 or 64-96)")
    p.add_argument("--ram",       help="RAM in GiB or range (e.g. 96 or 384-1536)")
    p.add_argument("--os",        default="ubuntu", help="OS (ubuntu/rhel/windows/…)")
    p.add_argument("--bandwidth", type=int, help="Bandwidth in Mbps (optional)")
    p.add_argument("--sap",       action="store_true", help="SAP-certified profiles only")

    # Region
    p.add_argument(
        "--region", default="us-south",
        help="IBM Cloud region slug (us-south / eu-de / in-che / …)",
    )

    # Account
    p.add_argument("--bss-account",     dest="bss_account",     default="",
                   help="BSS account ID")
    p.add_argument("--account-context", dest="account_context", default="",
                   help="Account context string")
    p.add_argument("--country",         default="USA",
                   help="Country code for pricing (USA / IND / …)")
    p.add_argument("--iam-token",       dest="iam_token", default="",
                   help="IAM Bearer token (optional)")
    p.add_argument("--cookies-file",    dest="cookies_file",
                   help="Path to JSON file containing browser cookies")
    p.add_argument("--session-file",    dest="session_file",
                   help="Path to JSON session file (from --capture-session)")

    # Modes
    p.add_argument("--use-playwright", action="store_true",
                   help="Use Playwright to auto-select profile from UI")
    p.add_argument("--headless",       action="store_true", default=True,
                   help="Run Playwright headless (default: True)")
    p.add_argument("--capture-session", action="store_true",
                   help="Open browser to capture IBM Cloud session, save to session.json")

    # Bulk
    p.add_argument("--bulk",
                   help="Path to JSON file with list of pricing request configs")

    # Output
    p.add_argument("--out-json",  default="pricing_results.json",
                   help="Output JSON file path")
    p.add_argument("--out-csv",   default="pricing_results.csv",
                   help="Output CSV file path")
    p.add_argument("--no-export", action="store_true",
                   help="Skip file export (print only)")

    return p


# ──────────────────────────────────────────────────────────────────────────────
# Session / account helpers
# ──────────────────────────────────────────────────────────────────────────────
def _load_account(args) -> AccountConfig:
    """
    Build AccountConfig from CLI args.
    Priority: --session-file > --cookies-file > individual flags.
    """
    # Session file (output of --capture-session) contains everything
    if args.session_file and Path(args.session_file).exists():
        with open(args.session_file) as f:
            sess = json.load(f)
        return AccountConfig(
            bss_account     = sess.get("bss_account",     args.bss_account),
            account_context = sess.get("account_context", args.account_context),
            country         = args.country,                # CLI flag always wins for country
            iam_token       = sess.get("iam_token",       args.iam_token),
            cookies         = sess.get("cookies",         {}),
        )

    cookies: dict = {}
    if args.cookies_file and Path(args.cookies_file).exists():
        with open(args.cookies_file) as f:
            cookies = json.load(f)

    return AccountConfig(
        bss_account     = args.bss_account,
        account_context = args.account_context,
        country         = args.country,
        iam_token       = args.iam_token,
        cookies         = cookies,
    )


# ──────────────────────────────────────────────────────────────────────────────
# Bulk config loader
# ──────────────────────────────────────────────────────────────────────────────
def _load_bulk(path: str, default_account: AccountConfig) -> list[PricingRequest]:
    with open(path) as f:
        items = json.load(f)
    reqs = []
    for item in items:
        acct = AccountConfig(
            bss_account     = item.get("bss_account",     default_account.bss_account),
            account_context = item.get("account_context", default_account.account_context),
            country         = item.get("country",         default_account.country),
            iam_token       = item.get("iam_token",       default_account.iam_token),
            cookies         = item.get("cookies",         default_account.cookies),
        )
        reqs.append(PricingRequest(
            region       = item["region"],
            plan_name    = item["plan"],
            vcpu         = item.get("vcpu", 0),
            ram          = item.get("ram", 0),
            os           = item.get("os", "ubuntu"),
            bandwidth    = item.get("bandwidth"),
            sap_required = item.get("sap", False),
            account      = acct,
        ))
    return reqs


# ──────────────────────────────────────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────────────────────────────────────
def main() -> None:
    parser = _build_parser()
    args   = parser.parse_args()

    # ── Capture session mode ─────────────────────────────────────────────────
    if args.capture_session:
        print("Opening browser for IBM Cloud authentication…")
        sess = capture_session(headless=False)
        out  = "session.json"
        Path(out).write_text(json.dumps(sess, indent=2))
        print(f"\n✔ Session saved to {out}")
        print(f"  bss_account     : {sess.get('bss_account', '')}")
        print(f"  account_context : {sess.get('account_context', '')}")
        print(f"  iam_token       : {'✔ captured' if sess.get('iam_token') else '✘ not found'}")
        print(f"  cookies         : {len(sess.get('cookies', {}))} captured")
        return

    account = _load_account(args)

    # ── Bulk mode ────────────────────────────────────────────────────────────
    if args.bulk:
        reqs    = _load_bulk(args.bulk, account)
        results = fetch_bulk(reqs)
        if not args.no_export:
            export_json(results, args.out_json)
            export_csv(results,  args.out_csv)
        return

    # ── Single mode ──────────────────────────────────────────────────────────
    plan_name = args.plan

    if args.use_playwright:
        if not args.vcpu or not args.ram:
            parser.error("--use-playwright requires both --vcpu and --ram")
        print(f"\nLaunching Playwright to select profile (vCPU={args.vcpu}, RAM={args.ram})…\n")
        profile_info = select_profile(
            vcpu_input   = args.vcpu,
            ram_input    = args.ram,
            sap_required = args.sap,
            headless     = args.headless,
        )
        plan_name = profile_info["profile"]
        print(
            f"Selected profile: {plan_name}  "
            f"(vCPU={profile_info.get('vcpu')}  RAM={profile_info.get('ram')} GiB)\n"
        )

    if not plan_name:
        parser.error("Provide --plan, or use --use-playwright with --vcpu and --ram")

    req = PricingRequest(
        region       = args.region,
        plan_name    = plan_name,
        vcpu         = int(args.vcpu.split("-")[0]) if args.vcpu else 0,
        ram          = int(args.ram.split("-")[0])  if args.ram  else 0,
        os           = args.os,
        bandwidth    = args.bandwidth,
        sap_required = args.sap,
        account      = account,
    )

    result = fetch_bm_price(req)
    result.print_summary()

    if not args.no_export:
        export_json([result], args.out_json)
        export_csv( [result], args.out_csv)
        print(f"Results saved → {args.out_json}  |  {args.out_csv}")


if __name__ == "__main__":
    main()