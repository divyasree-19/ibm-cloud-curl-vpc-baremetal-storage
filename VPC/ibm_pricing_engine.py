"""
IBM Cloud Bare Metal Pricing Engine
====================================
Uses GraphQL (IBM Cloud UI internal API) for pricing.
Uses Playwright ONLY for profile selection from the UI.
"""

from __future__ import annotations

import asyncio
import csv
import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ──────────────────────────────────────────────────────────────────────────────
# Logging setup
# ──────────────────────────────────────────────────────────────────────────────
LOG_DIR = Path("logs")
LOG_DIR.mkdir(exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(LOG_DIR / f"pricing_{datetime.now():%Y%m%d_%H%M%S}.log"),
    ],
)
logger = logging.getLogger("ibm.pricing")


# ──────────────────────────────────────────────────────────────────────────────
# Data models
# ──────────────────────────────────────────────────────────────────────────────
@dataclass
class AccountConfig:
    bss_account: str
    account_context: str
    country: str = "USA"          # e.g. "USA", "IND" — passed as query param, affects pricing
    iam_token: str = ""           # Bearer token captured from browser session
    cookies: dict[str, str] = field(default_factory=dict)


@dataclass
class PricingRequest:
    region: str                   # e.g. "us-south", "eu-de", "in-che"
    plan_name: str                # e.g. "bx2-metal-96x384"
    vcpu: int = 0
    ram: int = 0
    os: str = "ubuntu"
    bandwidth: Optional[int] = None
    sap_required: bool = False
    account: AccountConfig = field(default_factory=AccountConfig)


@dataclass
class MetricBreakdown:
    name: str
    sub_cost: float
    hourly_cost: float
    monthly_license_cost: float = 0.0


@dataclass
class PricingResult:
    profile: str
    region: str
    total_cost: float             # Committed monthly cost returned by API
    hourly_cost: float            # Hourly cost returned by API
    on_demand_monthly: float      # hourly_cost × 730 (no-commitment equivalent)
    discount: float               # on_demand_monthly − total_cost
    currency: str
    country: str
    breakdown: dict[str, float]
    metrics: list[MetricBreakdown]
    fetched_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())

    def to_dict(self) -> dict:
        d = asdict(self)
        d["metrics"] = [asdict(m) for m in self.metrics]
        return d

    def print_summary(self) -> None:
        print("\n" + "═" * 60)
        print(f"  Profile      : {self.profile}")
        print(f"  Region       : {self.region}")
        print(f"  Country      : {self.country}")
        print(f"  Currency     : {self.currency}")
        print(f"  Hourly       : {self.currency} {self.hourly_cost:.6f}")
        print(f"  On-demand/mo : {self.currency} {self.on_demand_monthly:,.4f}  (hourly × 730)")
        print(f"  Monthly      : {self.currency} {self.total_cost:,.2f}  (committed)")
        print(f"  Discount     : {self.currency} {self.discount:,.4f}  (on-demand − committed)")
        print("  ── Cost Breakdown ─────────────────────────────────────")
        for k, v in self.breakdown.items():
            print(f"  {k:<28}: {self.currency} {v:,.4f}")
        print("═" * 60 + "\n")


# ──────────────────────────────────────────────────────────────────────────────
# GraphQL client
# ──────────────────────────────────────────────────────────────────────────────
GRAPHQL_ENDPOINT = "https://cloud.ibm.com/infrastructure/data/graphql"

# Exact query observed in the browser network tab
BM_COST_QUERY = """
query getBMCost($bmCostInput: CalculateBareMetalCostInput!) {
  bareMetalResourceCost(input: $bmCostInput) {
    totalCost
    hourlyCost
    country
    currency
    measures {
      measure
      quantity
      __typename
    }
    metrics {
      name
      subCost
      hourlyCost
      monthlyLicenseCost
      __typename
    }
    __typename
  }
}
""".strip()


def _build_session(max_retries: int = 4, backoff_factor: float = 1.5) -> requests.Session:
    """Return a requests.Session with retry / backoff built in."""
    session = requests.Session()
    retry = Retry(
        total=max_retries,
        backoff_factor=backoff_factor,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["POST"],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def _build_headers(account: AccountConfig) -> dict[str, str]:
    """Construct headers that mimic a real IBM Cloud browser session."""
    headers = {
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Content-Type": "application/json",
        "Origin": "https://cloud.ibm.com",
        "Referer": "https://cloud.ibm.com/infrastructure/provision/bm",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "x-auth-resource-account": account.bss_account,
    }
    if account.iam_token:
        headers["Authorization"] = f"Bearer {account.iam_token}"
    return headers


def _build_query_params(account: AccountConfig) -> dict[str, str]:
    """Query params appended to the GraphQL URL — mirrors the browser request exactly."""
    return {
        "bss_account":     account.bss_account,
        "account_context": account.account_context,
        "country":         account.country,   # "USA", "IND", etc. — API returns pricing for this country
    }


def _region_to_datacenter(region: str) -> str:
    """
    Map IBM region slug → bare-metal datacenter/region ID used in GraphQL.
    Extend this map as needed.
    """
    _map = {
        "us-south": "dal-mon",
        "us-east":  "wdc-mon",
        "eu-de":    "fra-mon",
        "eu-gb":    "lon-mon",
        "jp-tok":   "tok-mon",
        "jp-osa":   "osa-mon",
        "au-syd":   "syd-mon",
        "ca-tor":   "ca-mon",
        "br-sao":   "sao-mon",
        "in-che":   "che-mon",
    }
    key = region.lower()
    if key in _map:
        return _map[key]
    # Accept raw datacenter IDs as-is (e.g. "dal-mon")
    return key


def fetch_bm_price(
    request: PricingRequest,
    session: Optional[requests.Session] = None,
    timeout: int = 30,
) -> PricingResult:
    """
    Call the IBM Cloud GraphQL endpoint and return a structured PricingResult.

    Discount formula (verified against browser):
        on_demand_monthly = hourly_cost × 730
        discount          = on_demand_monthly − total_cost
        e.g. 5.141 × 730 − 3493.89 = 259.04

    Raises:
        PermissionError  — 401 / 403 (stale session or bad account)
        RuntimeError     — 429 rate-limit
        ValueError       — GraphQL-level errors or empty response
        requests.HTTPError — other HTTP errors
    """
    if session is None:
        session = _build_session()

    account   = request.account
    region_id = _region_to_datacenter(request.region)

    # FIX: removed duplicate "operationName" key that was silently ignored by Python dicts
    payload = {
        "operationName": "getBMCost",
        "query": BM_COST_QUERY,
        "variables": {
            "bmCostInput": {
                "regionId": region_id,
                "planName": request.plan_name,
            }
        },
    }

    logger.info(
        "Querying price: profile=%s  region=%s (%s)  country=%s",
        request.plan_name, request.region, region_id, account.country,
    )

    resp = session.post(
        GRAPHQL_ENDPOINT,
        params=_build_query_params(account),
        headers=_build_headers(account),
        cookies=account.cookies,
        json=payload,
        timeout=timeout,
    )

    # ── HTTP-level errors ────────────────────────────────────────────────────
    if resp.status_code == 401:
        raise PermissionError(
            "401 Unauthorized — session expired or invalid. "
            "Re-run --capture-session to refresh session.json."
        )
    if resp.status_code == 403:
        raise PermissionError(
            f"403 Forbidden — check account permissions. URL: {resp.url}"
        )
    if resp.status_code == 429:
        raise RuntimeError("Rate-limited (429) — retry after back-off.")
    resp.raise_for_status()

    body: dict = resp.json()

    # ── GraphQL-level errors ─────────────────────────────────────────────────
    if "errors" in body:
        msgs = "; ".join(e.get("message", str(e)) for e in body["errors"])
        raise ValueError(
            f"GraphQL errors: {msgs}\n"
            "Hint: this usually means a stale/missing session. "
            "Re-run --capture-session to refresh session.json."
        )

    raw = body.get("data", {}).get("bareMetalResourceCost")
    if not raw:
        raise ValueError(f"Empty bareMetalResourceCost in response: {body}")

    # ── Parse core cost fields ───────────────────────────────────────────────
    total_cost  = float(raw["totalCost"])
    hourly_cost = float(raw["hourlyCost"])
    currency    = raw.get("currency", "USD")
    country     = raw.get("country", account.country)

    # FIX: correct discount formula — verified: 5.141 × 730 − 3493.89 = 259.04
    on_demand_monthly = round(hourly_cost * 730, 4)
    discount          = round(on_demand_monthly - total_cost, 4)

    # ── Parse metrics → breakdown ────────────────────────────────────────────
    metrics: list[MetricBreakdown] = []
    breakdown: dict[str, float] = {}

    for m in raw.get("metrics", []):
        name = m.get("name", "UNKNOWN")
        sc   = float(m.get("subCost") or 0)
        hc   = float(m.get("hourlyCost") or 0)
        mlc  = float(m.get("monthlyLicenseCost") or 0)
        metrics.append(MetricBreakdown(
            name=name,
            sub_cost=sc,
            hourly_cost=hc,
            monthly_license_cost=mlc,
        ))

        # Map raw metric names → human-readable breakdown keys
        if "SERVER_HOURS" in name or "COMPUTE" in name:
            breakdown["compute"] = sc
        elif "MBPS" in name or "BANDWIDTH" in name:
            breakdown["bandwidth"] = sc
        else:
            breakdown[name.lower()] = sc

    result = PricingResult(
        profile=request.plan_name,
        region=request.region,
        total_cost=total_cost,
        hourly_cost=hourly_cost,
        on_demand_monthly=on_demand_monthly,
        discount=discount,
        currency=currency,
        country=country,
        breakdown=breakdown,
        metrics=metrics,
    )

    logger.info(
        "Price fetched: %s %s  hourly=%s  on-demand/mo=%s  discount=%s",
        currency, total_cost, hourly_cost, on_demand_monthly, discount,
    )
    return result


# ──────────────────────────────────────────────────────────────────────────────
# Playwright — profile selection ONLY
# ──────────────────────────────────────────────────────────────────────────────
async def _select_profile_playwright(
    vcpu_input: str,
    ram_input: str,
    sap_required: bool = False,
    headless: bool = True,
) -> dict[str, Any]:
    """
    Use Playwright to:
      1. Navigate to IBM Cloud BM provision page.
      2. Read available vCPU / RAM filter chip options.
      3. Apply filters using cascade logic.
      4. Return the best matching profile name + specs.

    Does NOT extract any pricing from the page.
    """
    try:
        from playwright.async_api import async_playwright, TimeoutError as PWTimeout
    except ImportError:
        raise ImportError(
            "Playwright not installed. Run: pip install playwright && playwright install chromium"
        )

    BM_URL = "https://cloud.ibm.com/infrastructure/provision/bm"

    def _parse_range(val: str) -> tuple[int, int]:
        """Parse '64-96' → (64, 96) or '24' → (24, 24)."""
        parts = str(val).split("-")
        if len(parts) == 2:
            return int(parts[0]), int(parts[1])
        v = int(parts[0])
        return v, v

    vcpu_min, vcpu_max = _parse_range(vcpu_input)
    ram_min,  ram_max  = _parse_range(ram_input)
    is_range = (vcpu_min != vcpu_max) or (ram_min != ram_max)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=headless)
        ctx     = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            )
        )
        page = await ctx.new_page()

        logger.info("Playwright: navigating to %s", BM_URL)
        await page.goto(BM_URL, wait_until="networkidle", timeout=60_000)

        # ── Helper: read available filter chip values ────────────────────────
        async def _get_options(filter_label: str) -> list[int]:
            try:
                await page.wait_for_selector(
                    f"[data-filter-group='{filter_label}'] .bx--tag",
                    timeout=10_000,
                )
                chips = await page.query_selector_all(
                    f"[data-filter-group='{filter_label}'] .bx--tag"
                )
                vals = []
                for c in chips:
                    txt = (await c.inner_text()).strip().replace(",", "")
                    if txt.isdigit():
                        vals.append(int(txt))
                return sorted(vals)
            except PWTimeout:
                logger.warning("Could not read filter options for '%s'", filter_label)
                return []

        async def _next_available(options: list[int], minimum: int) -> Optional[int]:
            for v in options:
                if v >= minimum:
                    return v
            return None

        async def _click_chip(filter_label: str, value: int) -> bool:
            try:
                chip = page.locator(
                    f"[data-filter-group='{filter_label}'] .bx--tag",
                    has_text=str(value),
                ).first
                await chip.click(timeout=5_000)
                return True
            except Exception:
                return False

        async def _get_profile_count() -> int:
            try:
                rows = await page.query_selector_all("tr.bx--data-table-row[data-row-id]")
                return len(rows)
            except Exception:
                return 0

        async def _get_first_profile() -> dict[str, Any]:
            try:
                row = await page.query_selector("tr.bx--data-table-row[data-row-id]")
                if not row:
                    return {}
                plan  = await row.get_attribute("data-row-id") or ""
                cells = await row.query_selector_all("td")
                texts = [await c.inner_text() for c in cells]
                vcpu_val = (
                    int(texts[1].strip())
                    if len(texts) > 1 and texts[1].strip().isdigit()
                    else 0
                )
                ram_val = (
                    int(texts[2].strip().replace(",", "").replace("GiB", "").strip())
                    if len(texts) > 2
                    else 0
                )
                return {"profile": plan, "vcpu": vcpu_val, "ram": ram_val}
            except Exception as exc:
                logger.warning("Could not parse profile row: %s", exc)
                return {}

        # ── SAP filter ───────────────────────────────────────────────────────
        if sap_required:
            logger.info("Playwright: enabling SAP filter")
            try:
                sap_toggle = page.locator("input[id*='sap'], label:has-text('SAP')").first
                await sap_toggle.click(timeout=5_000)
            except Exception:
                logger.warning("SAP filter not found — skipping")

        # ── Read available options ───────────────────────────────────────────
        cpu_options = await _get_options("vCPU")
        ram_options = await _get_options("RAM")
        logger.info("Available vCPU options: %s", cpu_options)
        logger.info("Available RAM  options: %s", ram_options)

        # ── Determine effective filter bounds ────────────────────────────────
        eff_cpu_min = await _next_available(cpu_options, vcpu_min) or vcpu_min
        eff_cpu_max = await _next_available(cpu_options, vcpu_max) or vcpu_max
        eff_ram_min = await _next_available(ram_options, ram_min)  or ram_min
        eff_ram_max = await _next_available(ram_options, ram_max)  or ram_max

        logger.info(
            "Effective filter — CPU: [%s–%s]  RAM: [%s–%s]",
            eff_cpu_min, eff_cpu_max, eff_ram_min, eff_ram_max,
        )

        # ── Apply initial filters ────────────────────────────────────────────
        await _click_chip("vCPU", eff_cpu_min)
        if eff_cpu_min != eff_cpu_max:
            await _click_chip("vCPU", eff_cpu_max)
        await _click_chip("RAM", eff_ram_min)
        if eff_ram_min != eff_ram_max:
            await _click_chip("RAM", eff_ram_max)

        await page.wait_for_timeout(1500)
        count = await _get_profile_count()
        logger.info("Profiles after initial filter: %d", count)

        # ── Expand if no profiles found (range mode) ─────────────────────────
        if count == 0 and is_range:
            for r_opt in ram_options:
                if r_opt > eff_ram_max:
                    logger.info("Expanding RAM max to %s", r_opt)
                    await _click_chip("RAM", r_opt)
                    await page.wait_for_timeout(1000)
                    count = await _get_profile_count()
                    if count > 0:
                        break

        if count == 0 and is_range:
            for c_opt in cpu_options:
                if c_opt > eff_cpu_max:
                    logger.info("Expanding CPU max to %s", c_opt)
                    await _click_chip("vCPU", c_opt)
                    await page.wait_for_timeout(1000)
                    count = await _get_profile_count()
                    if count > 0:
                        break

        # ── Expand if no profiles found (single mode) ────────────────────────
        if count == 0 and not is_range:
            for r_opt in ram_options:
                if r_opt >= eff_ram_max:
                    logger.info("Trying RAM = %s (single mode)", r_opt)
                    await _click_chip("RAM", r_opt)
                    await page.wait_for_timeout(1000)
                    count = await _get_profile_count()
                    if count > 0:
                        eff_ram_max = r_opt
                        break

        if count == 0 and not is_range:
            for c_opt in cpu_options:
                if c_opt >= eff_cpu_max:
                    logger.info("Trying CPU = %s (single mode)", c_opt)
                    await _click_chip("vCPU", c_opt)
                    await page.wait_for_timeout(1000)
                    count = await _get_profile_count()
                    if count > 0:
                        eff_cpu_max = c_opt
                        break

        profile_info = await _get_first_profile()
        await browser.close()

    if not profile_info:
        raise RuntimeError(
            f"No bare-metal profiles found for vCPU={vcpu_input}, "
            f"RAM={ram_input}, SAP={sap_required}"
        )

    logger.info("Selected profile: %s", profile_info)
    return profile_info


def select_profile(
    vcpu_input: str,
    ram_input: str,
    sap_required: bool = False,
    headless: bool = True,
) -> dict[str, Any]:
    """Synchronous wrapper around the async Playwright profile selector."""
    return asyncio.run(
        _select_profile_playwright(vcpu_input, ram_input, sap_required, headless)
    )


# ──────────────────────────────────────────────────────────────────────────────
# Session auto-capture via Playwright
# ──────────────────────────────────────────────────────────────────────────────
async def _capture_session_playwright(headless: bool = False) -> dict[str, Any]:
    """
    Open IBM Cloud login in a real browser, wait for the user to authenticate,
    then capture cookies + Authorization token from a live GraphQL request.
    Returns: {cookies: {…}, iam_token: "…", bss_account: "…", account_context: "…"}
    """
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        raise ImportError(
            "Install playwright: pip install playwright && playwright install chromium"
        )

    captured: dict[str, Any] = {}

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=headless)
        ctx  = await browser.new_context()
        page = await ctx.new_page()

        def _on_request(req):
            if "infrastructure/data/graphql" in req.url:
                hdrs = req.headers
                if "authorization" in hdrs:
                    captured["iam_token"] = hdrs["authorization"].replace("Bearer ", "")
                from urllib.parse import urlparse, parse_qs
                qs = parse_qs(urlparse(req.url).query)
                captured["bss_account"]     = qs.get("bss_account",     [""])[0]
                captured["account_context"] = qs.get("account_context", [""])[0]

        page.on("request", _on_request)

        logger.info("Opening IBM Cloud login — please authenticate in the browser window.")
        await page.goto("https://cloud.ibm.com/login", wait_until="networkidle")
        await page.wait_for_url("**/dashboard**", timeout=300_000)
        await page.goto(
            "https://cloud.ibm.com/infrastructure/provision/bm",
            wait_until="networkidle",
        )
        await page.wait_for_timeout(5000)

        cookies_list = await ctx.cookies()
        captured["cookies"] = {c["name"]: c["value"] for c in cookies_list}
        await browser.close()

    return captured


def capture_session(headless: bool = False) -> dict[str, Any]:
    """Synchronous wrapper for session capture."""
    return asyncio.run(_capture_session_playwright(headless))


# ──────────────────────────────────────────────────────────────────────────────
# Export helpers
# ──────────────────────────────────────────────────────────────────────────────
def export_json(results: list[PricingResult], path: str = "pricing_results.json") -> None:
    data = [r.to_dict() for r in results]
    Path(path).write_text(json.dumps(data, indent=2))
    logger.info("JSON exported → %s", path)


def export_csv(results: list[PricingResult], path: str = "pricing_results.csv") -> None:
    if not results:
        return
    rows = []
    for r in results:
        row = {
            "profile":          r.profile,
            "region":           r.region,
            "country":          r.country,
            "currency":         r.currency,
            "hourly_cost":      r.hourly_cost,
            "on_demand_monthly": r.on_demand_monthly,
            "total_cost":       r.total_cost,
            "discount":         r.discount,
            "fetched_at":       r.fetched_at,
        }
        row.update({f"breakdown_{k}": v for k, v in r.breakdown.items()})
        rows.append(row)

    fieldnames = list(rows[0].keys())
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    logger.info("CSV exported → %s", path)


# ──────────────────────────────────────────────────────────────────────────────
# Bulk / parallel execution
# ──────────────────────────────────────────────────────────────────────────────
def fetch_bulk(
    requests_list: list[PricingRequest],
    max_workers: int = 4,
) -> list[PricingResult]:
    """
    Fetch pricing for multiple configs in parallel using ThreadPoolExecutor.
    Failed requests are logged but do not abort the batch.
    """
    session = _build_session()
    results: list[PricingResult] = []

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        future_map = {
            pool.submit(fetch_bm_price, req, session): req
            for req in requests_list
        }
        for future in as_completed(future_map):
            req = future_map[future]
            try:
                result = future.result()
                results.append(result)
                result.print_summary()
            except Exception as exc:
                logger.error(
                    "Failed: profile=%s region=%s — %s",
                    req.plan_name, req.region, exc,
                )

    return results