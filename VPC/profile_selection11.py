import requests
import os
from dotenv import load_dotenv

load_dotenv()

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"
IBM_IAM_URL     = "https://iam.cloud.ibm.com/identity/token"


# -----------------------------
# IAM TOKEN
# -----------------------------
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


# -----------------------------
# HEADERS
# -----------------------------
def get_headers(token):
    return {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}"
    }


# -------------------------------------------------------
# IMAGE MAP
# TWO formats:
#   api_id       → used in profile-based mode (cx3d etc.)
#   display_name → used in VSI generic mode   (ux2d etc.)
# -------------------------------------------------------
IMAGE_MAP = {
    "sap":    ("is.image.rhelsaphana2", "Red Hat Enterprise Linux SAP HANA"),
    "rhel":   ("is.image.rhel2",        "Red Hat Enterprise Linux-new"),
    "ubuntu": ("is.image.ubuntu22",     "Ubuntu Linux-new"),
}

def resolve_image(image_input):
    key = image_input.lower().strip()
    for k, (api_id, display_name) in IMAGE_MAP.items():
        if k in key:
            return api_id, display_name
    return key, key


# -----------------------------
# NORMALIZE INPUTS
# -----------------------------
def normalize_inputs(vcpu, memory, storage, image_input):
    if storage <= 0:
        storage = 100
    api_id, display_name = resolve_image(image_input)
    return vcpu, memory, storage, api_id, display_name


# -----------------------------
# FETCH PROFILES
# -----------------------------
def fetch_profiles(token, region):
    query = """
    query provisionVSFetchSizeData($filter: ManagedResourcesFilter) {
      flavors(filter: $filter) {
        nodes {
          id
          name
          memorySize
          numberOfVirtualCPUs
        }
      }
    }
    """
    res = requests.post(
        IBM_GRAPHQL_URL,
        json={"query": query, "variables": {"filter": {"regionID": region}}},
        headers=get_headers(token)
    )
    data = res.json()
    if "errors" in data:
        print("❌ Profile fetch error:", data["errors"])
        return []
    return data["data"]["flavors"]["nodes"]


# -------------------------------------------------------
# INSTANCE STORAGE LOOKUP
# For ux2d profiles, Instance storage ≠ RAM (memorySize).
# Confirmed: ux2d-36x1008 → RAM=1008 GB, Instance storage=1080 GB
# Ratio = 15/14. Hardcoded map + formula fallback.
# -------------------------------------------------------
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


# -----------------------------
# PROFILE TYPE HELPER
# -----------------------------
def is_vsi_generic_profile(name):
    return any(name.lower().startswith(p) for p in ("ux", "mx", "hx", "ox", "vx"))


# -----------------------------
# SELECT PROFILE
# -----------------------------
def get_ceiling(val, arr):
    arr = sorted(set(arr))
    for x in arr:
        if x >= val:
            return x
    return arr[-1]

def select_best(profiles, vcpu_input, ram_input):
    profiles = [p for p in profiles if "z" not in p["name"].lower()]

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


# ------------------------------------------------------------------
# VSI COST QUERY
# ------------------------------------------------------------------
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

# ------------------------------------------------------------------
# BOOT VOLUME COST QUERY
# ------------------------------------------------------------------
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


# ------------------------------------------------------------------
# BUILD VSI PAYLOAD
# ------------------------------------------------------------------
def build_vsi_payload(region, profile, vcpu, memory, storage,
                      image_api_id, image_display_name):
    name = profile["name"]

    if is_vsi_generic_profile(name):
        instance_storage = get_instance_storage(name, profile["memorySize"])
        print(f"⚙️  Mode: VSI generic pricing  (planName='vsi', planPerProfile=False)")
        print(f"     IMAGE      → '{image_display_name}'")
        print(f"     IS_STORAGE → {instance_storage}  (instance storage ≠ memorySize={profile['memorySize']})")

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
                        {"measure": "IMAGE",      "quantity": image_display_name},
                        {"measure": "IS_STORAGE", "quantity": instance_storage},
                    ]
                }
            }
        }

    else:
        effective_storage = storage + 420
        print(f"⚙️  Mode: Profile-based pricing  (planName='{name}', planPerProfile=True)")
        print(f"     IMAGE      → '{image_api_id}'")
        print(f"     IS_STORAGE → {effective_storage}  (user {storage} + 420 boot)")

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
                        {"measure": "IMAGE",                "quantity": image_api_id},
                        {"measure": "IS_STORAGE",           "quantity": effective_storage},
                        {"measure": "INSTANCE_MULTI_TENANT","quantity": 1},
                    ]
                }
            }
        }


# ------------------------------------------------------------------
# CALL VSI COST API
# ------------------------------------------------------------------
def get_vsi_cost(token, payload):
    res  = requests.post(IBM_GRAPHQL_URL, json=payload, headers=get_headers(token))
    data = res.json()
    if "errors" in data:
        print("\n❌ IBM VSI API Error:")
        for e in data["errors"]:
            print(" ", e.get("message", e))
        return None
    return data["data"]["virtualServerResourceCost"]


# ------------------------------------------------------------------
# CALL BOOT VOLUME COST API
# ------------------------------------------------------------------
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
                "measures": [
                    {"measure": "VOLUME", "quantity": storage_gb}
                ]
            }
        }
    }
    res  = requests.post(IBM_GRAPHQL_URL, json=payload, headers=get_headers(token))
    data = res.json()
    if "errors" in data:
        print("❌ Boot volume cost error:", data["errors"])
        return None
    return data["data"]["blockVolumeResourceCost"]


# ------------------------------------------------------------------
# MAIN
# ------------------------------------------------------------------
if __name__ == "__main__":
    print("\n🌍 IBM VSI AUTO COST CALCULATOR\n")

    token = get_iam_token()
    print("✅ IAM Token generated automatically")

    region      = input("Region (e.g. us-south): ").strip()
    vcpu        = int(input("vCPU: "))
    memory      = int(input("RAM (GB): "))
    storage     = int(input("Storage (GB): "))
    image_input = input("OS Image (sap/rhel/ubuntu or full id): ").strip()

    vcpu, memory, storage, image_api_id, image_display_name = normalize_inputs(
        vcpu, memory, storage, image_input
    )

    profiles = fetch_profiles(token, region)
    if not profiles:
        print("❌ No profiles found")
        exit()

    best = select_best(profiles, vcpu, memory)
    if not best:
        print("❌ No matching profile found")
        exit()

    print("\n✅ SELECTED PROFILE")
    print(f"  Name             : {best['name']}")
    print(f"  vCPU             : {best['numberOfVirtualCPUs']}")
    print(f"  RAM              : {best['memorySize']} GB")
    print(f"  Instance Storage : {get_instance_storage(best['name'], best['memorySize'])} GB")

    # ── Call 1: VSI cost ──────────────────────────────────────────────
    vsi_payload = build_vsi_payload(
        region, best,
        best["numberOfVirtualCPUs"], best["memorySize"],
        storage, image_api_id, image_display_name
    )
    vsi_result = get_vsi_cost(token, vsi_payload)

    # ── Call 2: Boot volume cost ──────────────────────────────────────
    print(f"\n⚙️  Fetching boot volume cost  (VOLUME={storage} GB, planName='general-purpose')")
    boot_result = get_boot_volume_cost(token, region, storage)

    if vsi_result and boot_result:

        # ── RAW precise hourly values from API (never rounded) ────────
        vsi_total_hourly = vsi_result.get("hourlyCost", 0)   # VSI + OS combined
        boot_hourly_raw  = boot_result.get("hourlyCost", 0)  # boot volume

        # ── IMAGE hourly: sum OS licence metrics / 730 ────────────────
        # Only OS metrics summed — hidden IBM costs excluded
        image_monthly = sum(
            m["subCost"]
            for m in vsi_result.get("metrics", [])
            if any(k in m["name"].upper()
                   for k in ("REDHAT", "UBUNTU", "SAP", "WINDOWS"))
        )
        image_hourly_raw = image_monthly / 730

        # ── VSI-only hourly: TOTAL - IMAGE ✅ ─────────────────────────
        vsi_only_hourly_raw = vsi_total_hourly - image_hourly_raw

        # ── Grand total: add all RAW hourly values, THEN × 730 ────────
        # ✅ This matches IBM UI exactly — IBM adds precise hourly values
        #    first, then multiplies. Never sum monthly components.
        grand_hourly_raw  = vsi_total_hourly + boot_hourly_raw
        grand_monthly_raw = grand_hourly_raw * 730   # ← KEY: raw × 730

        # ── Display values rounded to match IBM UI format ─────────────
        # IBM UI shows 3 decimal places for hourly, 2 for monthly
        vsi_h   = round(vsi_only_hourly_raw,  3)
        img_h   = round(image_hourly_raw,      3)
        boot_h  = round(boot_hourly_raw,       3)
        total_h = round(grand_hourly_raw,      3)
        total_m = round(grand_monthly_raw,     2)

        print("\n")
        print("=" * 52)
        print("  💰 COST SUMMARY  (matches IBM UI)")
        print("=" * 52)
        print(f"  {'Virtual server instance':<28} ${vsi_h:.3f}/hr")
        print(f"    {'36 vCPUs':<26}")
        print(f"    {str(best['memorySize']) + ' GiB RAM':<26}")
        print(f"    {str(get_instance_storage(best['name'], best['memorySize'])) + ' GB Instance storage':<26}")
        print(f"  {'Image':<28} ${img_h:.3f}/hr")
        print(f"  {'Boot volume (' + str(storage) + ' GB)':<28} ${boot_h:.3f}/hr")
        print(f"  {'─' * 44}")
        print(f"  {'Subtotal':<28} ${total_m:,.2f}/mo")
        print(f"  {'Total hourly':<28} ${total_h:.3f}/hr")
        print(f"  {'Currency':<28} {vsi_result.get('currency')}")
        print("=" * 52)

        print("\n📊 VSI COST BREAKDOWN")
        print("-" * 52)
        for m in vsi_result.get("metrics", []):
            print(f"  {m['name']:<35} ${m['subCost']:.4f}/mo")

        print("\n📦 BOOT VOLUME")
        print("-" * 52)
        print(f"  {'BLOCK_STORAGE (general-purpose)':<35} ${boot_result.get('totalCost'):.4f}/mo")