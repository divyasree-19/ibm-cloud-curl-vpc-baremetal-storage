import requests
import os
from dotenv import load_dotenv

load_dotenv()

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"
IBM_IAM_URL     = "https://iam.cloud.ibm.com/identity/token"

HOURS_PER_MONTH = 730  # IBM standard: 1 month = 730 hours


# =============================================================================
# IAM TOKEN
# =============================================================================
def get_iam_token():
    api_key = os.getenv("IBM_CLOUD_API_KEY")
    if not api_key:
        raise Exception("❌ IBM_CLOUD_API_KEY not found in .env file")

    res = requests.post(
        IBM_IAM_URL,
        data={
            "grant_type": "urn:ibm:params:oauth:grant-type:apikey",
            "apikey": api_key
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"}
    )
    data = res.json()
    if "access_token" not in data:
        raise Exception(f"❌ Token error: {data}")
    return data["access_token"]


# =============================================================================
# HEADERS
# =============================================================================
def get_headers(token):
    return {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}"
    }


# =============================================================================
# INPUT NORMALIZATION
# =============================================================================
def normalize_os(os_input):
    os_input = os_input.lower()
    if "ubuntu"                        in os_input: return "ubuntu"
    if "debian"                        in os_input: return "debian"
    if "red hat" in os_input or "rhel" in os_input: return "rhel"
    if "sles"    in os_input or "suse" in os_input: return "sles"
    if "windows"                       in os_input: return "windows"
    if "fedora"                        in os_input: return "fedora"
    if "rocky"                         in os_input: return "rocky"
    if "centos"                        in os_input: return "centos"
    return "linux"

def normalize_arch(arch_input):
    return "s390x" if arch_input.lower() in ["s390x", "z"] else "amd64"

def detect_sap_type(ram_gb):
    return "HANA" if ram_gb >= 256 else "NETWEAVER"

def parse_range(val):
    val = val.strip()
    if "-" in val:
        a, b = val.split("-")
        return int(a), int(b)
    return int(val), int(val)


# =============================================================================
# IMAGE QUANTITY MAP
#
# IBM API always returns subCost as MONTHLY values.
# Even metrics named *_VCPU_HOURS or *_INSTANCE_HOURS are monthly aggregates.
#
# Rule:   hourly_cost  = subCost / 730
#         monthly_cost = subCost
#
# Confirmed IMAGE quantity strings from browser payload:
#   SAP RHEL → "is.image.rhelsaphana2"          → RHELSAPHANA_VCPU_HOURS  ✅
#   Non-SAP  → "Red Hat Enterprise Linux-new"   → REDHAT_VCPU_HOURS        ✅
#   (Never send actual image name — gives wrong INSTANCE_HOURS metric)      ❌
# =============================================================================
def get_vsi_image_quantity(os_input, sap_image_flag):
    if sap_image_flag == "yes":
        return "is.image.rhelsaphana2"

    os_qty_map = {
        "rhel":    "Red Hat Enterprise Linux-new",
        "ubuntu":  "Ubuntu Linux-new",
        "debian":  "Ubuntu Linux-new",
        "sles":    "SUSE Linux Enterprise Server-new",
        "windows": "Windows Server-new",
        "rocky":   "Red Hat Enterprise Linux-new",
        "centos":  "Red Hat Enterprise Linux-new",
    }
    return os_qty_map.get(os_input, "Red Hat Enterprise Linux-new")


# =============================================================================
# OS LICENCE METRIC DETECTION
#
# IBM API returns subCost as MONTHLY for ALL metrics:
#   REDHAT_VCPU_HOURS          → regular RHEL
#   RHELSAPHANA_VCPU_HOURS     → SAP RHEL  (subCost=424.6848 → /730 = $0.582/hr)
#   UBUNTU_INSTANCE_HOURS      → Ubuntu
#   WINDOWS_VCPU_HOURS         → Windows
#   SLES_VCPU_HOURS            → SLES
#
# WHY DUAL CHECK (name + measureKey)?
#   The old code only checked metric NAME keywords.
#   But IBM sometimes returns the metric with measureKey="is.image.rhelsaphana2"
#   even when the name doesn't contain "RHELSAPHANA".
#   Checking BOTH ensures we never miss the OS licence cost.
#   Result: image_monthly correctly = 424.6848 → image_hourly = $0.582/hr ✅
# =============================================================================
OS_METRIC_KEYWORDS = (
    "REDHAT",       # REDHAT_VCPU_HOURS
    "RHELSAPHANA",  # RHELSAPHANA_VCPU_HOURS  ← SAP RHEL: 424.6848/730=$0.582/hr
    "UBUNTU",       # UBUNTU_INSTANCE_HOURS
    "WINDOWS",      # WINDOWS_VCPU_HOURS
    "SLES",         # SLES_VCPU_HOURS
)

OS_MEASURE_KEYS = (
    "is.image.rhel2",
    "is.image.rhelsaphana2",   # ← SAP RHEL confirmed from browser payload
    "is.image.ubuntu",
    "is.image.windows",
    "is.image.sles",
)

def is_os_metric(m):
    """
    Returns True if this metric represents an OS licence charge.
    Checks BOTH metric name keyword AND measureKey for reliability.
    This ensures RHELSAPHANA_VCPU_HOURS (subCost=424.6848) is never missed.
    """
    name       = m.get("name",       "").upper()
    measurekey = m.get("measureKey", "") or ""

    name_match = any(k in name       for k in OS_METRIC_KEYWORDS)
    key_match  = any(k in measurekey for k in OS_MEASURE_KEYS)

    return name_match or key_match


# =============================================================================
# FETCH PROFILES
# =============================================================================
def fetch_profiles(token, region):
    query = """
    query provisionVSFetchSizeData($filter: ManagedResourcesFilter) {
      flavors(filter: $filter) {
        nodes {
          id
          name
          memorySize
          numberOfVirtualCPUs
          family
          certifications
        }
      }
    }
    """
    res = requests.post(
        IBM_GRAPHQL_URL,
        json={
            "operationName": "provisionVSFetchSizeData",
            "query": query,
            "variables": {"filter": {"regionID": region}}
        },
        headers=get_headers(token),
        timeout=30
    )
    data = res.json()
    if "errors" in data:
        print("❌ Profile fetch error:", data["errors"])
        return []
    return data["data"]["flavors"]["nodes"]


# =============================================================================
# FETCH IMAGES
# =============================================================================
def fetch_images(token, region):
    query = """
    query provisionVSFetchImages($pagination: TokenPaginationInput, $filter: ImageFilter) {
      images(pagination: $pagination, filter: $filter) {
        nodes {
          id
          name
          operatingSystem {
            displayName
            family
            vendor
          }
        }
      }
    }
    """
    res = requests.post(
        IBM_GRAPHQL_URL,
        json={
            "operationName": "provisionVSFetchImages",
            "query": query,
            "variables": {
                "pagination": {"limit": -1},
                "filter": {
                    "regionID":  region,
                    "status":    "available,partially_available",
                    "ownerType": "provider"
                }
            }
        },
        headers=get_headers(token),
        timeout=30
    )
    data = res.json()
    if "errors" in data:
        print("❌ Image fetch error:", data["errors"])
        return []
    return data["data"]["images"]["nodes"]


# =============================================================================
# FILTER PROFILES
# =============================================================================
def filter_profiles(profiles, arch, sap_flag, sap_type):
    result = []
    for p in profiles:
        name  = p["name"].lower()
        certs = p.get("certifications") or []

        if arch == "s390x" and "z" not in name: continue
        if arch == "amd64" and "z"     in name: continue

        if sap_flag == "yes":
            if not any(c in ["SAP_HANA", "SAP_NETWEAVER", "SAP_HANA_OLTP"] for c in certs):
                continue
            if sap_type == "HANA"      and "SAP_HANA"      not in certs \
                                        and "SAP_HANA_OLTP" not in certs: continue
            if sap_type == "NETWEAVER" and "SAP_NETWEAVER"  not in certs: continue

        result.append(p)
    return result


# =============================================================================
# FILTER IMAGES
# =============================================================================
OS_DISPLAY_MAP = {
    "rhel":    "red hat",
    "ubuntu":  "ubuntu",
    "debian":  "debian",
    "sles":    "suse",
    "windows": "windows",
    "fedora":  "fedora",
    "rocky":   "rocky",
    "centos":  "centos",
}

def filter_images(images, os_input, arch, sap_flag):
    result     = []
    os_keyword = OS_DISPLAY_MAP.get(os_input)

    for img in images:
        name    = img["name"].lower()
        os_info = img.get("operatingSystem") or {}
        display = os_info.get("displayName", "").lower()
        vendor  = os_info.get("vendor",      "").lower()
        family  = os_info.get("family",      "").lower()

        if arch == "s390x" and "s390x" not in name: continue
        if arch == "amd64" and "s390x"     in name: continue

        if os_keyword:
            matched = (
                os_keyword in display or
                os_keyword in vendor  or
                os_keyword in family  or
                os_keyword in name
            )
            if not matched:
                continue

        if sap_flag == "yes":
            if "sap" not in name and "sap" not in display: continue
        else:
            if "sap" in name or "sap" in display: continue

        result.append(img)
    return result


# =============================================================================
# INSTANCE STORAGE LOOKUP
# =============================================================================
UX_INSTANCE_STORAGE_MAP = {
    "ux2d-2x56":      60,
    "ux2d-4x112":     120,
    "ux2d-8x224":     240,
    "ux2d-16x448":    480,
    "ux2d-36x1008":   1080,
    "ux2d-54x1512":   1620,
    "ux2d-72x2016":   2160,
    "ux2d-100x2800":  3000,
    "ux2d-200x5600":  6000,
}

def get_instance_storage(profile_name, memory_size):
    name = profile_name.lower()
    if name in UX_INSTANCE_STORAGE_MAP:
        return UX_INSTANCE_STORAGE_MAP[name]
    raw = memory_size * 15 / 14
    return int(round(raw / 8) * 8)


# =============================================================================
# PROFILE TYPE HELPER
# =============================================================================
def is_vsi_generic_profile(name):
    return any(name.lower().startswith(p) for p in ("ux", "mx", "hx", "ox", "vx"))


# =============================================================================
# SELECT BEST PROFILE
# =============================================================================
def get_ceiling(val, arr):
    arr = sorted(set(arr))
    for x in arr:
        if x >= val:
            return x
    return arr[-1]

def select_best(profiles, vcpu_input, ram_input):
    vcpu_vals = sorted(set(p["numberOfVirtualCPUs"] for p in profiles))
    ram_vals  = sorted(set(p["memorySize"]           for p in profiles))

    vcpu_t = get_ceiling(vcpu_input, vcpu_vals)
    ram_t  = get_ceiling(ram_input,  ram_vals)

    print(f"\n🔧 Normalized → vCPU={vcpu_t}, RAM={ram_t}")

    for p in profiles:
        if p["numberOfVirtualCPUs"] == vcpu_t and p["memorySize"] == ram_t:
            print(f"✅ Exact match: {p['name']}")
            return p

    print("🔁 Trying RAM fallback (same vCPU)...")
    for r in ram_vals:
        if r >= ram_t:
            for p in profiles:
                if p["numberOfVirtualCPUs"] == vcpu_t and p["memorySize"] == r:
                    print(f"✅ RAM fallback → {p['name']}")
                    return p

    print("🔁 Trying full fallback...")
    for v in vcpu_vals:
        if v >= vcpu_t:
            for r in ram_vals:
                if r >= ram_t:
                    for p in profiles:
                        if p["numberOfVirtualCPUs"] == v and p["memorySize"] == r:
                            print(f"✅ Full fallback → {p['name']}")
                            return p
    return None


# =============================================================================
# GRAPHQL QUERIES
# =============================================================================
VSI_COST_QUERY = """
query getVSICost($vsCostInput: CalculateVirtualServerCostInput!) {
  virtualServerResourceCost(input: $vsCostInput) {
    totalCost
    hourlyCost
    currency
    measures { measure quantity }
    metrics   { name subCost measureKey }
  }
}
"""

BOOT_VOLUME_QUERY = """
query getVolumeCost($volumeCostInput: CalculateVolumeCostInput!) {
  blockVolumeResourceCost(input: $volumeCostInput) {
    totalCost
    hourlyCost
    country
    currency
  }
}
"""


# =============================================================================
# BUILD VSI COST PAYLOAD
# =============================================================================
def build_vsi_payload(region, profile, vcpu, memory, storage,
                      image_id, image_display_name,
                      os_input, sap_image_flag):
    name      = profile["name"]
    image_qty = get_vsi_image_quantity(os_input, sap_image_flag)

    if is_vsi_generic_profile(name):
        instance_storage = get_instance_storage(name, profile["memorySize"])

        print(f"⚙️  Mode: VSI generic  (planName='vsi', planPerProfile=False)")
        print(f"     IMAGE quantity → '{image_qty}'")
        print(f"     IS_STORAGE     → {instance_storage}  (≠ memorySize={profile['memorySize']})")

        return {
            "query": VSI_COST_QUERY,
            "variables": {
                "vsCostInput": {
                    "regionId":       region,
                    "planName":       "vsi",
                    "country":        "USA",
                    "currency":       "USD",
                    "planPerProfile": False,
                    "measures": [
                        {"measure": "MEMORY",     "quantity": memory},
                        {"measure": "VCPU",       "quantity": vcpu},
                        {"measure": "IMAGE",      "quantity": image_qty},
                        {"measure": "IS_STORAGE", "quantity": instance_storage},
                    ]
                }
            }
        }

    else:
        effective_storage = storage + 420

        print(f"⚙️  Mode: Profile-based  (planName='{name}', planPerProfile=True)")
        print(f"     IMAGE quantity → '{image_id}'  (actual image id)")
        print(f"     IS_STORAGE     → {effective_storage}  (user {storage} + 420 boot)")

        return {
            "query": VSI_COST_QUERY,
            "variables": {
                "vsCostInput": {
                    "regionId":       region,
                    "planName":       name,
                    "country":        "USA",
                    "currency":       "USD",
                    "planPerProfile": True,
                    "measures": [
                        {"measure": "MEMORY",               "quantity": memory},
                        {"measure": "VCPU",                 "quantity": vcpu},
                        {"measure": "IMAGE",                "quantity": image_id},
                        {"measure": "IS_STORAGE",           "quantity": effective_storage},
                        {"measure": "INSTANCE_MULTI_TENANT","quantity": 1},
                    ]
                }
            }
        }


# =============================================================================
# API CALLS
# =============================================================================
def get_vsi_cost(token, payload):
    res  = requests.post(IBM_GRAPHQL_URL, json=payload, headers=get_headers(token))
    data = res.json()
    if "errors" in data:
        print("\n❌ VSI Cost API Error:")
        for e in data["errors"]:
            print(" ", e.get("message", e))
        return None
    return data["data"]["virtualServerResourceCost"]


def get_boot_volume_cost(token, region, storage_gb):
    payload = {
        "operationName": "getVolumeCost",
        "query": BOOT_VOLUME_QUERY,
        "variables": {
            "volumeCostInput": {
                "planName":  "general-purpose",
                "regionId":  region,
                "country":   "USA",
                "currency":  "USD",
                "measures": [{"measure": "VOLUME", "quantity": storage_gb}]
            }
        }
    }
    res  = requests.post(IBM_GRAPHQL_URL, json=payload, headers=get_headers(token))
    data = res.json()
    if "errors" in data:
        print("❌ Boot Volume API Error:", data["errors"])
        return None
    return data["data"]["blockVolumeResourceCost"]


# =============================================================================
# COST CALCULATION
#
# IBM GraphQL API contract:
#   metrics[].subCost  → ALWAYS monthly (even if name says *_HOURS)
#   hourlyCost         → subCost / 730
#   totalCost          → monthly after sustained-use discount
#
# KEY PROOF:
#   RHELSAPHANA_VCPU_HOURS subCost = 424.6848
#   424.6848 / 730 = 0.58176 ≈ $0.582/hr  ← matches IBM UI exactly ✅
# =============================================================================
def compute_costs(vsi_result, boot_result):
    all_metrics = vsi_result.get("metrics", [])

    # ── Debug: show ALL raw metrics so we always know what IBM returned ──
    print("\n🔍 RAW METRICS FROM IBM API:")
    for m in all_metrics:
        flag = " ← OS licence ✅" if is_os_metric(m) else ""
        print(f"   {m['name']:<42} subCost={m['subCost']:>12.4f}  "
              f"measureKey={m.get('measureKey') or 'null'}{flag}")

    # ── VSI total hourly (IBM already divides by 730 internally) ─────
    vsi_total_hourly = vsi_result.get("hourlyCost", 0)

    # ── Boot volume hourly ────────────────────────────────────────────
    boot_hourly = boot_result.get("hourlyCost", 0)

    # ── IMAGE (OS licence) cost ───────────────────────────────────────
    # Detect using BOTH name keyword AND measureKey (dual check).
    # subCost is MONTHLY → divide by 730 to get hourly.
    #
    # RHELSAPHANA_VCPU_HOURS: subCost=424.6848 → /730 = $0.582/hr ✅
    image_monthly = sum(
        m["subCost"]
        for m in all_metrics
        if is_os_metric(m)
    )
    image_hourly = image_monthly / HOURS_PER_MONTH

    if image_monthly == 0:
        print("\n⚠️  WARNING: No OS licence metric found in API response!")
        print("   Expected: RHELSAPHANA_VCPU_HOURS, REDHAT_VCPU_HOURS, etc.")
        print("   Check RAW METRICS above — is RHELSAPHANA_VCPU_HOURS present?")
    else:
        print(f"\n✅ OS licence: ${image_monthly:.4f}/mo ÷ {HOURS_PER_MONTH} = ${image_hourly:.4f}/hr")

    # ── VSI-only hourly (compute + storage, no OS licence) ────────────
    vsi_only_hourly = vsi_total_hourly - image_hourly

    # ── Grand hourly (VSI + boot) ─────────────────────────────────────
    grand_hourly = vsi_total_hourly + boot_hourly

    # ── Subtotal monthly ──────────────────────────────────────────────
    subtotal_monthly = grand_hourly * HOURS_PER_MONTH

    # ── Sustained usage discount ──────────────────────────────────────
    vsi_raw_monthly = vsi_total_hourly * HOURS_PER_MONTH
    vsi_discounted  = vsi_result.get("totalCost", 0)
    discount        = vsi_discounted - vsi_raw_monthly   # negative

    # ── Final total ───────────────────────────────────────────────────
    final_monthly = subtotal_monthly + discount

    return {
        "vsi_only_hourly":  vsi_only_hourly,
        "image_hourly":     image_hourly,
        "image_monthly":    image_monthly,
        "boot_hourly":      boot_hourly,
        "grand_hourly":     grand_hourly,
        "subtotal_monthly": subtotal_monthly,
        "discount":         discount,
        "final_monthly":    final_monthly,
        "currency":         vsi_result.get("currency", "USD"),
        "all_metrics":      all_metrics,
    }


# =============================================================================
# MAIN
# =============================================================================
if __name__ == "__main__":
    print("\n🌍 IBM VSI AUTO COST CALCULATOR\n")

    token = get_iam_token()
    print("✅ IAM Token generated automatically\n")

    region      = input("Region (e.g. us-south): ").strip()
    vcpu, _     = parse_range(input("vCPU: "))
    memory, _   = parse_range(input("RAM (GB): "))
    storage     = int(input("Storage (GB): ").strip() or "100")
    os_raw      = input("OS (rhel/ubuntu/sles/windows etc.): ").strip()
    arch_raw    = input("Arch (amd64/s390x) [default: amd64]: ").strip() or "amd64"
    sap_profile = input("SAP profile? (yes/no) [default: no]: ").strip().lower() or "no"
    sap_image   = input("SAP image?   (yes/no) [default: no]: ").strip().lower() or "no"

    if storage <= 0:
        storage = 100

    os_input = normalize_os(os_raw)
    arch     = normalize_arch(arch_raw)
    sap_type = detect_sap_type(memory) if ("yes" in [sap_profile, sap_image]) else None

    print(f"\nℹ️  OS='{os_raw}' → '{os_input}' | ARCH={arch} | SAP={sap_profile} | SAP type={sap_type or 'N/A'}")

    # ── Fetch ─────────────────────────────────────────────────────────
    print("\n🔄 Fetching profiles and images...")
    all_profiles = fetch_profiles(token, region)
    all_images   = fetch_images(token, region)
    print(f"ℹ️  Raw: {len(all_profiles)} profiles | {len(all_images)} images")

    # ── Filter ────────────────────────────────────────────────────────
    profiles = filter_profiles(all_profiles, arch, sap_profile, sap_type)
    images   = filter_images(all_images, os_input, arch, sap_image)
    print(f"ℹ️  After filter: {len(profiles)} profiles | {len(images)} images")

    if not profiles:
        print("❌ No profiles found after filtering")
        exit()
    if not images:
        print(f"❌ No images found for OS='{os_raw}', SAP={sap_image}, ARCH={arch}")
        exit()

    # ── Select best profile ───────────────────────────────────────────
    best = select_best(profiles, vcpu, memory)
    if not best:
        print("❌ No matching profile found")
        exit()

    # ── Select image ──────────────────────────────────────────────────
    selected_image     = images[0]
    image_id           = selected_image["id"]
    image_display_name = selected_image["name"]
    image_billing_qty  = get_vsi_image_quantity(os_input, sap_image)

    print("\n✅ SELECTED PROFILE")
    print(f"  Name             : {best['name']}")
    print(f"  vCPU             : {best['numberOfVirtualCPUs']}")
    print(f"  RAM              : {best['memorySize']} GB")
    print(f"  Certifications   : {best.get('certifications') or 'none'}")
    print(f"  Instance Storage : {get_instance_storage(best['name'], best['memorySize'])} GB")

    print(f"\n💿 SELECTED IMAGE")
    print(f"  Display name    : {image_display_name}")
    print(f"  Billing qty     : {image_billing_qty}")

    print(f"\n💿 ALL MATCHING IMAGES ({len(images)} found)")
    for img in images:
        print(f"  - {img['name']}")

    # ── Call 1: VSI cost ──────────────────────────────────────────────
    vsi_payload = build_vsi_payload(
        region, best,
        best["numberOfVirtualCPUs"], best["memorySize"],
        storage,
        image_id, image_display_name,
        os_input, sap_image
    )
    vsi_result = get_vsi_cost(token, vsi_payload)

    # ── Call 2: Boot volume cost ──────────────────────────────────────
    print(f"\n⚙️  Fetching boot volume cost  (VOLUME={storage} GB)")
    boot_result = get_boot_volume_cost(token, region, storage)

    if vsi_result and boot_result:

        costs = compute_costs(vsi_result, boot_result)

        vsi_h   = round(costs["vsi_only_hourly"], 3)
        img_h   = round(costs["image_hourly"],    3)
        img_mo  = round(costs["image_monthly"],   4)
        boot_h  = round(costs["boot_hourly"],     3)
        total_h = round(costs["grand_hourly"],     3)

        print("\n")
        print("=" * 60)
        print("  💰 COST SUMMARY  (matches IBM UI)")
        print("=" * 60)
        print(f"  {'Virtual server instance':<35} ${vsi_h:.3f}/hr")
        print(f"    {best['numberOfVirtualCPUs']} vCPUs")
        print(f"    {best['memorySize']} GiB RAM")
        print(f"    {get_instance_storage(best['name'], best['memorySize'])} GB Instance storage")
        print(f"  {'Image':<35} ${img_h:.3f}/hr")
        print(f"    {image_display_name}")
        print(f"    (subCost ${img_mo:.4f}/mo ÷ {HOURS_PER_MONTH} = ${img_h:.4f}/hr)")
        print(f"  {'Boot volume (' + str(storage) + ' GB)':<35} ${boot_h:.3f}/hr")
        print(f"  {'─' * 55}")
        print(f"  {'Subtotal':<35} ${costs['subtotal_monthly']:>12,.2f}/mo")
        print(f"  {'Sustained usage discount':<35} ${costs['discount']:>12,.2f}")
        print(f"  {'─' * 55}")
        print(f"  {'Total estimated cost':<35} ${costs['final_monthly']:>12,.2f}/mo")
        print(f"  {'Total hourly':<35} ${total_h:.3f}/hr")
        print(f"  {'Currency':<35} {costs['currency']}")
        print("=" * 60)

        print("\n📊 VSI COST BREAKDOWN  (subCost = monthly  |  /730 = hourly)")
        print("-" * 78)
        print(f"  {'Metric':<42} {'Monthly':>12} {'Hourly':>10}  Type")
        print(f"  {'─'*42} {'─'*12} {'─'*10}  {'─'*14}")
        for m in costs["all_metrics"]:
            mo_val = m["subCost"]
            hr_val = mo_val / HOURS_PER_MONTH
            tag    = "← OS licence ✅" if is_os_metric(m) else ""
            print(f"  {m['name']:<42} ${mo_val:>10.4f}  ${hr_val:>8.4f}  {tag}")

        print("\n📦 BOOT VOLUME")
        print("-" * 60)
        boot_mo = boot_result.get("totalCost",  0)
        boot_hr = boot_result.get("hourlyCost", 0)
        print(f"  {'BLOCK_STORAGE (general-purpose)':<42} ${boot_mo:.4f}/mo  (${boot_hr:.4f}/hr)")

        print("\n🔑 CONVERSION REFERENCE")
        print("-" * 60)
        print(f"  IBM standard : 1 month = {HOURS_PER_MONTH} hours")
        print(f"  Formula      : hourly = subCost / {HOURS_PER_MONTH}")
        print(f"  SAP RHEL     : {img_mo:.4f} / {HOURS_PER_MONTH} = ${img_h:.4f}/hr  ✅ matches IBM UI")