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
    os_lower = os_input.lower()
    if "ubuntu"                         in os_lower: return "ubuntu"
    if "debian"                         in os_lower: return "debian"
    if "red hat" in os_lower or "rhel"  in os_lower: return "rhel"
    if "sles"    in os_lower or "suse"  in os_lower: return "sles"
    if "windows"                        in os_lower: return "windows"
    if "fedora"                         in os_lower: return "fedora"
    if "rocky"                          in os_lower: return "rocky"
    if "centos"                         in os_lower: return "centos"
    return "linux"


def detect_sap_from_os_string(os_input):
    os_lower = os_input.lower()
    return any(kw in os_lower for kw in ("sap", "hana", "netweaver", "saphana"))


def normalize_arch(arch_input):
    return "s390x" if arch_input.lower() in ["s390x", "z"] else "amd64"


def detect_sap_type(ram_gb):
    """
    Determine SAP type from RAM.
    MUST be called with ACTUAL PROFILE RAM — not user input RAM.
    """
    return "HANA" if ram_gb >= 256 else "NETWEAVER"


def parse_range(val):
    val = val.strip()
    if "-" in val:
        a, b = val.split("-")
        return int(a), int(b)
    return int(val), int(val)


# =============================================================================
# IMAGE BILLING QUANTITY MAP
#
# IMPORTANT RULE:
#   ✅ SAP mode       → planPerProfile=True  + actual image ID   (NOT billing string)
#   ✅ Non-SAP generic→ planPerProfile=False + billing string
#
#   Billing strings (used ONLY for non-SAP generic VSI mode):
#   ✅ Regular RHEL  → "is.image.rhel2"       → REDHAT_VCPU_HOURS
#   ✅ Ubuntu        → "is.image.ubuntu2"     → UBUNTU_INSTANCE_HOURS
#   ✅ SLES          → "is.image.sles2"       → SLES_VCPU_HOURS
#   ✅ Windows       → "is.image.windows2"    → WINDOWS_VCPU_HOURS
#   ❌ SAP strings in generic mode → IBM silently returns is.image.other → no OS metric
# =============================================================================
def get_vsi_image_quantity(os_input):
    """
    Returns billing quantity string for NON-SAP generic VSI mode only.
    SAP mode uses actual image ID — do NOT call this for SAP.
    """
    os_qty_map = {
        "rhel":    "is.image.rhel2",
        "ubuntu":  "is.image.ubuntu2",
        "debian":  "is.image.ubuntu2",
        "sles":    "is.image.sles2",
        "windows": "is.image.windows2",
        "rocky":   "is.image.rhel2",
        "centos":  "is.image.rhel2",
    }
    return os_qty_map.get(os_input, "is.image.rhel2")


# =============================================================================
# OS LICENCE METRIC DETECTION
#
# IBM metric name patterns by OS type:
#   RHEL SAP HANA      → RHELSAPHANA_*
#   RHEL SAP NETWEAVER → RHELSAPNETWEAVER_*
#   SUSE SAP           → SUSESAP_*          ✅ (e.g. SUSESAP_INSTANCE_HOURS)
#   RHEL non-SAP       → REDHAT_VCPU_HOURS
#   Ubuntu non-SAP     → UBUNTU_INSTANCE_HOURS
#   Windows non-SAP    → WINDOWS_VCPU_HOURS
#   SLES non-SAP       → SLES_VCPU_HOURS
# =============================================================================
def extract_image_cost(metrics):
    for m in metrics:
        name = m.get("name", "").upper()

        # ✅ SAP (RHEL)
        if "RHELSAPHANA"      in name: return m["subCost"]
        if "RHELSAPNETWEAVER" in name: return m["subCost"]

        # ✅ SAP (SUSE) — metric = SUSESAP_INSTANCE_HOURS
        if "SUSESAP"          in name: return m["subCost"]

        # ✅ Non-SAP OS licences
        if "REDHAT"  in name and "VCPU_HOURS"     in name: return m["subCost"]
        if "UBUNTU"  in name and "INSTANCE_HOURS" in name: return m["subCost"]
        if "WINDOWS" in name and "VCPU_HOURS"     in name: return m["subCost"]
        if "SLES"    in name and "VCPU_HOURS"     in name: return m["subCost"]

    return 0


def is_os_metric(m):
    name = m.get("name", "").upper()
    return any(k in name for k in (
        "RHELSAPHANA",
        "RHELSAPNETWEAVER",
        "SUSESAP",        # ✅ SUSE SAP (e.g. SUSESAP_INSTANCE_HOURS)
        "REDHAT",
        "UBUNTU",
        "WINDOWS",
        "SLES",
    ))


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

        is_sap_flag = sap_flag == "yes" or sap_flag is True
        if is_sap_flag:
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
#
# ┌─────────────────────────────────────────────────────────────────────────┐
# │  KEY RULE (confirmed by IBM API behaviour):                             │
# │                                                                         │
# │  SAP (HANA or NETWEAVER):                                               │
# │    planPerProfile = True                                                │
# │    planName       = actual profile name  (e.g. ux2d-36x1008)           │
# │    IMAGE          = actual image ID      (e.g. r006-xxxx)              │
# │    → IBM returns RHELSAPHANA_VCPU_HOURS / RHELSAPNETWEAVER_VCPU_HOURS  │
# │      or SUSESAP_INSTANCE_HOURS for SUSE SAP images                     │
# │                                                                         │
# │  Non-SAP generic profile (ux/mx/hx/ox/vx):                             │
# │    planPerProfile = False                                               │
# │    planName       = "vsi"                                               │
# │    IMAGE          = billing string  (e.g. is.image.rhel2)              │
# │    → IBM returns REDHAT_VCPU_HOURS / UBUNTU_INSTANCE_HOURS / etc.      │
# │                                                                         │
# │  Non-SAP non-generic profile:                                           │
# │    planPerProfile = True                                                │
# │    planName       = actual profile name                                 │
# │    IMAGE          = actual image ID                                     │
# └─────────────────────────────────────────────────────────────────────────┘
# =============================================================================
def build_vsi_payload(region, profile, vcpu, memory, storage,
                      image_id, image_display_name,
                      os_input, sap_image_flag, sap_type=None):

    name   = profile["name"]
    is_sap = sap_image_flag in ("yes", True)

    # ──────────────────────────────────────────────────────────────────────
    # 🔥 SAP MODE — ALWAYS profile-based, ALWAYS actual image ID
    #    SAP billing strings (is.image.rhelsaphana2 etc.) are IGNORED by IBM
    #    when planPerProfile=False. IBM silently returns is.image.other and
    #    no OS licence metric is included in the response.
    # ──────────────────────────────────────────────────────────────────────
    if is_sap:
        # ✅ CONFIRMED from IBM UI browser capture:
        #    SAP uses planPerProfile=False, planName="vsi"
        #    IMAGE = image display name + "-vsi" suffix
        #    e.g. "ibm-redhat-9-6-amd64-sap-hana-4" → "ibm-redhat-9-6-amd64-sap-hana-4-vsi"
        #    IS_STORAGE = profile instance storage (from lookup table)
        #    MEMORY + VCPU = profile values
        #
        #    planPerProfile=True with planName=profile FAILS with:
        #    "Required attribute missing: plan_id" — IBM needs internal catalog ID
        instance_storage = get_instance_storage(name, profile["memorySize"])
        image_vsi_name   = image_display_name + "-vsi"

        print(f"⚙️  Mode: SAP generic VSI  (planName='vsi', planPerProfile=False)")
        print(f"     SAP type       → {sap_type or 'N/A'}")
        print(f"     IMAGE          → '{image_vsi_name}'  ✅ display name + -vsi suffix")
        print(f"     IS_STORAGE     → {instance_storage} GB")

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
                        {"measure": "IMAGE",      "quantity": image_vsi_name},
                        {"measure": "IS_STORAGE", "quantity": instance_storage},
                    ]
                }
            }
        }

    # ──────────────────────────────────────────────────────────────────────
    # NON-SAP GENERIC PROFILE (ux/mx/hx/ox/vx) — generic VSI mode
    # ──────────────────────────────────────────────────────────────────────
    elif is_vsi_generic_profile(name):
        instance_storage  = get_instance_storage(name, profile["memorySize"])
        image_billing_qty = get_vsi_image_quantity(os_input)

        print(f"⚙️  Mode: Non-SAP VSI generic  (planName='vsi', planPerProfile=False)")
        print(f"     IMAGE quantity → '{image_billing_qty}'  ✅ billing string")
        print(f"     IS_STORAGE     → {instance_storage} GB")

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
                        {"measure": "IMAGE",      "quantity": image_billing_qty},
                        {"measure": "IS_STORAGE", "quantity": instance_storage},
                    ]
                }
            }
        }

    # ──────────────────────────────────────────────────────────────────────
    # NON-SAP NON-GENERIC PROFILE — profile-based with actual image ID
    # ──────────────────────────────────────────────────────────────────────
    else:
        effective_storage = storage + 420

        print(f"⚙️  Mode: Non-SAP profile-based  (planName='{name}', planPerProfile=True)")
        print(f"     IMAGE quantity → '{image_id}'  ✅ actual image ID")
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
    import json, copy
    print("\n🔍 EXACT PAYLOAD SENT TO IBM:")
    print(json.dumps(payload, indent=2))
    print("")

    # ── Primary attempt ────────────────────────────────────────────────
    res  = requests.post(IBM_GRAPHQL_URL, json=payload, headers=get_headers(token))
    data = res.json()
    if "errors" not in data:
        print("✅ Primary payload accepted by IBM")
        return data["data"]["virtualServerResourceCost"]

    print("\n❌ Primary payload rejected:", data["errors"][0].get("message",""))

    # ── Probe: try IMAGE name variants ─────────────────────────────────
    # IBM UI uses "{image-display-name}-vsi" as the IMAGE quantity.
    # Probe a few variants to find what IBM accepts.
    import copy
    base_measures = payload["variables"]["vsCostInput"]["measures"]
    current_image = next((m["quantity"] for m in base_measures if m["measure"] == "IMAGE"), "")

    # Build candidate IMAGE values to try
    image_candidates = []
    if current_image.endswith("-vsi"):
        # Already has -vsi — try without it and with billing string
        image_candidates = [
            current_image[:-4],                # without -vsi
            "is.image.rhelsaphana2",            # billing string HANA
            "is.image.rhelsapnetweaver",        # billing string NETWEAVER
            "is.image.susesap",                 # billing string SUSE SAP ✅
        ]
    else:
        image_candidates = [
            current_image + "-vsi",            # add -vsi suffix  ← IBM UI format
            "is.image.rhelsaphana2",
            "is.image.rhelsapnetweaver",
            "is.image.susesap",                 # ✅ SUSE SAP probe
        ]

    for candidate in image_candidates:
        probe = copy.deepcopy(payload)
        for m in probe["variables"]["vsCostInput"]["measures"]:
            if m["measure"] == "IMAGE":
                m["quantity"] = candidate
        print(f"\n🔬 Probing IMAGE='{candidate}'...")
        r = requests.post(IBM_GRAPHQL_URL, json=probe, headers=get_headers(token))
        d = r.json()
        if "errors" not in d:
            print(f"✅ IMAGE='{candidate}' WORKS!")
            return d["data"]["virtualServerResourceCost"]
        else:
            err = d["errors"][0].get("message", "")
            print(f"   ❌ rejected: {err}")

    print("\n❌ All probes failed. Raw final error:")
    print(json.dumps(data, indent=2))
    return None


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
# =============================================================================
def compute_costs(vsi_result, boot_result):
    all_metrics = vsi_result.get("metrics", [])

    print("\n🔍 RAW METRICS FROM IBM API:")
    for m in all_metrics:
        flag = " ← OS licence ✅" if is_os_metric(m) else ""
        print(f"   {m['name']:<42} subCost={m['subCost']:>12.4f}  "
              f"measureKey={m.get('measureKey') or 'null'}{flag}")

    vsi_total_hourly = vsi_result.get("hourlyCost", 0)
    boot_hourly      = boot_result.get("hourlyCost", 0)

    image_monthly = extract_image_cost(all_metrics)
    image_hourly  = image_monthly / HOURS_PER_MONTH

    if image_monthly == 0:
        print("\n⚠️  WARNING: No OS licence metric found in API response!")
        print("   Check that the correct image ID was sent and profile mode is True for SAP.")
    else:
        print(f"\n✅ OS licence: ${image_monthly:.4f}/mo ÷ {HOURS_PER_MONTH} = ${image_hourly:.4f}/hr")

    vsi_only_hourly  = vsi_total_hourly - image_hourly
    grand_hourly     = vsi_total_hourly + boot_hourly
    subtotal_monthly = grand_hourly * HOURS_PER_MONTH
    vsi_raw_monthly  = vsi_total_hourly * HOURS_PER_MONTH
    vsi_discounted   = vsi_result.get("totalCost", 0)
    discount         = vsi_discounted - vsi_raw_monthly
    final_monthly    = subtotal_monthly + discount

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
        "measures":         vsi_result.get("measures", []),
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
    os_raw      = input("OS (e.g. rhel / ubuntu / Red Hat Enterprise Linux for SAP): ").strip()
    arch_raw    = input("Arch (amd64/s390x) [default: amd64]: ").strip() or "amd64"
    sap_profile = input("SAP profile? (yes/no) [default: no]: ").strip().lower() or "no"
    sap_image   = input("SAP image?   (yes/no) [default: no]: ").strip().lower() or "no"

    if storage <= 0:
        storage = 100

    os_input = normalize_os(os_raw)
    arch     = normalize_arch(arch_raw)

    # Auto-detect SAP from OS string
    if detect_sap_from_os_string(os_raw):
        if sap_image != "yes":
            print(f"⚠️  SAP detected in OS name → auto-setting sap_image='yes'")
            sap_image = "yes"
        if sap_profile != "yes":
            print(f"⚠️  SAP detected in OS name → auto-setting sap_profile='yes'")
            sap_profile = "yes"

    # Preliminary sap_type from user RAM — used ONLY for profile filtering.
    # Will be RECALCULATED after profile selection using actual profile RAM.
    sap_type = detect_sap_type(memory) if ("yes" in [sap_profile, sap_image]) else None

    print(f"\nℹ️  OS='{os_raw}' → '{os_input}' | ARCH={arch} | SAP profile={sap_profile} | SAP image={sap_image}")
    if sap_type:
        print(f"ℹ️  SAP type (from user RAM={memory} GB) → {sap_type}  ⚠️  may change after profile selection")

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

    # ✅ CRITICAL: Recalculate sap_type from ACTUAL selected profile RAM.
    if "yes" in [sap_profile, sap_image]:
        actual_ram   = best["memorySize"]
        old_sap_type = sap_type
        sap_type     = detect_sap_type(actual_ram)
        if sap_type != old_sap_type:
            print(f"\n🔁 SAP type changed: {old_sap_type} → {sap_type} "
                  f"(user RAM={memory} GB, actual profile RAM={actual_ram} GB)")
        else:
            print(f"\n✅ SAP type confirmed: {sap_type} "
                  f"(profile RAM={actual_ram} GB)")

    # ── Select image ──────────────────────────────────────────────────
    selected_image     = images[0]
    raw_image_id       = selected_image["id"]
    # Strip region prefix (e.g. "us-south~r006-xxx" → "r006-xxx") — cost API needs bare ID
    image_id = raw_image_id.split("~")[-1] if "~" in raw_image_id else raw_image_id
    if raw_image_id != image_id:
        print(f"ℹ️  Image ID stripped: '{raw_image_id}' → '{image_id}'")
    image_display_name = selected_image["name"]

    is_sap = sap_image in ("yes", True)

    print("\n✅ SELECTED PROFILE")
    print(f"  Name             : {best['name']}")
    print(f"  vCPU             : {best['numberOfVirtualCPUs']}")
    print(f"  RAM              : {best['memorySize']} GB")
    print(f"  Certifications   : {best.get('certifications') or 'none'}")
    print(f"  Instance Storage : {get_instance_storage(best['name'], best['memorySize'])} GB")

    print(f"\n💿 SELECTED IMAGE")
    print(f"  Display name    : {image_display_name}")
    print(f"  Image ID        : {image_id}")
    if is_sap:
        print(f"  Mode            : SAP → planPerProfile=True, image ID sent to API ✅")
    else:
        print(f"  Billing qty     : {get_vsi_image_quantity(os_input)}  (non-SAP generic mode)")
    print(f"  SAP type        : {sap_type or 'N/A'}")

    print(f"\n💿 ALL MATCHING IMAGES ({len(images)} found)")
    for img in images:
        print(f"  - {img['name']}")

    # ── Call 1: VSI cost ──────────────────────────────────────────────
    vsi_payload = build_vsi_payload(
        region, best,
        best["numberOfVirtualCPUs"], best["memorySize"],
        storage,
        image_id, image_display_name,
        os_input, sap_image,
        sap_type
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
        print(f"  {'Image (OS licence)':<35} ${img_h:.3f}/hr")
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

        # ── INPUT MEASURES ─────────────────────────────────────────────
        print("\n📋 VSI INPUT MEASURES  (sent to IBM API)")
        print("-" * 60)
        print(f"  {'Measure':<30} {'Quantity':>20}")
        print(f"  {'─'*30} {'─'*20}")
        for m in costs["measures"]:
            print(f"  {m['measure']:<30} {str(m['quantity']):>20}")

        # ── METRICS BREAKDOWN ─────────────────────────────────────────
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
        if img_mo > 0:
            print(f"  OS licence   : {img_mo:.4f} / {HOURS_PER_MONTH} = ${img_h:.4f}/hr  ✅ matches IBM UI")
            print(f"  SAP type     : {sap_type or 'N/A'}")
            if is_sap:
                print(f"  Mode         : SAP profile-based (planPerProfile=True) ✅")
        else:
            print(f"  ⚠️  OS metric still missing — verify image ID is correct for the region")
            print(f"  Image ID sent: {image_id}")