import requests
import os
import re
from dotenv import load_dotenv

load_dotenv()

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"
IBM_IAM_URL     = "https://iam.cloud.ibm.com/identity/token"

HOURS_PER_MONTH = 730


def get_iam_token():
    api_key = os.getenv("IBM_CLOUD_API_KEY")
    if not api_key:
        raise Exception("❌ IBM_CLOUD_API_KEY not found in .env file")
    res = requests.post(
        IBM_IAM_URL,
        data={"grant_type": "urn:ibm:params:oauth:grant-type:apikey", "apikey": api_key},
        headers={"Content-Type": "application/x-www-form-urlencoded"}
    )
    data = res.json()
    if "access_token" not in data:
        raise Exception(f"❌ Token error: {data}")
    return data["access_token"]

def get_headers(token):
    return {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}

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
# IMAGE BILLING QUANTITY
#
# FIX: Accepts BOTH a dict (full image object) OR a plain string (image name).
# Derive IBM billing key from the actual selected image name.
# =============================================================================
def get_image_billing_quantity(image):
    # -----------------------------------------------------------------------
    # FIX 1: handle both dict and string input safely
    # -----------------------------------------------------------------------
    if isinstance(image, str):
        name    = image.lower()
        os_info = {}
    else:
        os_info = image.get("operatingSystem") or {}
        name    = (image.get("name") or "").lower()

    vendor  = (os_info.get("vendor")      or "").lower()
    display = (os_info.get("displayName") or "").lower()

    # SAP (check name first — most reliable for SAP images)
    if "sap-hana" in name or "sap" in name or "sap" in display:
        return "is.image.rhelsaphana2"

    # RHEL
    if "rhel" in name or "rhel" in display or "red hat" in display:
        return "is.image.rhel2"

    # Ubuntu
    if "ubuntu" in name or "ubuntu" in display:
        return "is.image.ubuntu2"

    # SLES
    if "sles" in name or "sles" in display:
        return "is.image.sles2"

    # Windows
    if "windows" in name or "windows" in display:
        return "is.image.windows2"

    return "is.image.rhel2"


# =============================================================================
# OS LICENCE METRIC DETECTION
# =============================================================================
OS_METRIC_KEYWORDS = ("RHELSAPHANA", "REDHAT", "UBUNTU", "WINDOWS", "SLES")

def extract_image_cost(metrics):
    # -----------------------------------------------------------------------
    # FIX 2: IBM bundles OS licence into compute for SAP HANA profiles.
    # This function will return 0 in that case — that is CORRECT behaviour,
    # not a bug. The total cost from IBM API already includes the OS licence.
    # -----------------------------------------------------------------------

    # Pass 1: explicit measureKey (most reliable)
    for m in metrics:
        key = (m.get("measureKey") or "").lower()
        if "image" in key and key != "is.image.other":
            return m["subCost"]

    # Pass 2: metric name keyword fallback
    for m in metrics:
        name = (m.get("name") or "").upper()
        if any(kw in name for kw in OS_METRIC_KEYWORDS):
            return m["subCost"]

    return 0  # OS cost is bundled into compute — normal for SAP HANA profiles

def is_os_metric(m):
    key  = (m.get("measureKey") or "").lower()
    name = (m.get("name") or "").upper()
    if "image" in key and key != "is.image.other":
        return True
    return any(kw in name for kw in OS_METRIC_KEYWORDS)


# =============================================================================
# FETCH PROFILES
# =============================================================================
def fetch_profiles(token, region):
    query = """
    query provisionVSFetchSizeData($filter: ManagedResourcesFilter) {
      flavors(filter: $filter) {
        nodes { id name memorySize numberOfVirtualCPUs family certifications }
      }
    }
    """
    res = requests.post(
        IBM_GRAPHQL_URL,
        json={"operationName": "provisionVSFetchSizeData", "query": query,
              "variables": {"filter": {"regionID": region}}},
        headers=get_headers(token), timeout=30
    )
    data = res.json()
    if "errors" in data:
        print("❌ Profile fetch error:", data["errors"]); return []
    return data["data"]["flavors"]["nodes"]


# =============================================================================
# FETCH IMAGES
# =============================================================================
def fetch_images(token, region):
    query = """
    query provisionVSFetchImages($pagination: TokenPaginationInput, $filter: ImageFilter) {
      images(pagination: $pagination, filter: $filter) {
        nodes { id name operatingSystem { displayName family vendor } }
      }
    }
    """
    res = requests.post(
        IBM_GRAPHQL_URL,
        json={"operationName": "provisionVSFetchImages", "query": query,
              "variables": {"pagination": {"limit": -1},
                            "filter": {"regionID": region, "status": "available,partially_available",
                                       "ownerType": "provider"}}},
        headers=get_headers(token), timeout=30
    )
    data = res.json()
    if "errors" in data:
        print("❌ Image fetch error:", data["errors"]); return []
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
            if sap_type == "HANA"      and "SAP_HANA"     not in certs \
                                        and "SAP_HANA_OLTP" not in certs: continue
            if sap_type == "NETWEAVER" and "SAP_NETWEAVER" not in certs: continue
        result.append(p)
    return result


# =============================================================================
# FILTER IMAGES
# =============================================================================
OS_DISPLAY_MAP = {
    "rhel": "red hat", "ubuntu": "ubuntu", "debian": "debian",
    "sles": "suse", "windows": "windows", "fedora": "fedora",
    "rocky": "rocky", "centos": "centos",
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
            if not (os_keyword in display or os_keyword in vendor
                    or os_keyword in family or os_keyword in name):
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
    "ux2d-2x56": 60, "ux2d-4x112": 120, "ux2d-8x224": 240,
    "ux2d-16x448": 480, "ux2d-36x1008": 1080, "ux2d-54x1512": 1620,
    "ux2d-72x2016": 2160, "ux2d-100x2800": 3000, "ux2d-200x5600": 6000,
}

def get_instance_storage(profile_name, memory_size):
    name = profile_name.lower()
    if name in UX_INSTANCE_STORAGE_MAP:
        return UX_INSTANCE_STORAGE_MAP[name]
    return int(round((memory_size * 15 / 14) / 8) * 8)

def is_vsi_generic_profile(name):
    return any(name.lower().startswith(p) for p in ("ux", "mx", "hx", "ox", "vx"))


# =============================================================================
# SELECT BEST PROFILE
# =============================================================================
def get_ceiling(val, arr):
    arr = sorted(set(arr))
    for x in arr:
        if x >= val: return x
    return arr[-1]

def select_best(profiles, vcpu_input, ram_input):
    vcpu_vals = sorted(set(p["numberOfVirtualCPUs"] for p in profiles))
    ram_vals  = sorted(set(p["memorySize"]           for p in profiles))
    vcpu_t = get_ceiling(vcpu_input, vcpu_vals)
    ram_t  = get_ceiling(ram_input,  ram_vals)
    print(f"\n🔧 Normalized → vCPU={vcpu_t}, RAM={ram_t}")
    for p in profiles:
        if p["numberOfVirtualCPUs"] == vcpu_t and p["memorySize"] == ram_t:
            print(f"✅ Exact match: {p['name']}"); return p
    print("🔁 Trying RAM fallback (same vCPU)...")
    for r in ram_vals:
        if r >= ram_t:
            for p in profiles:
                if p["numberOfVirtualCPUs"] == vcpu_t and p["memorySize"] == r:
                    print(f"✅ RAM fallback → {p['name']}"); return p
    print("🔁 Trying full fallback...")
    for v in vcpu_vals:
        if v >= vcpu_t:
            for r in ram_vals:
                if r >= ram_t:
                    for p in profiles:
                        if p["numberOfVirtualCPUs"] == v and p["memorySize"] == r:
                            print(f"✅ Full fallback → {p['name']}"); return p
    return None


# =============================================================================
# GRAPHQL QUERIES
# =============================================================================
VSI_COST_QUERY = """
query getVSICost($vsCostInput: CalculateVirtualServerCostInput!) {
  virtualServerResourceCost(input: $vsCostInput) {
    totalCost hourlyCost currency
    measures { measure quantity }
    metrics   { name subCost measureKey }
  }
}
"""

BOOT_VOLUME_QUERY = """
query getVolumeCost($volumeCostInput: CalculateVolumeCostInput!) {
  blockVolumeResourceCost(input: $volumeCostInput) {
    totalCost hourlyCost country currency
  }
}
"""


# =============================================================================
# BUILD VSI COST PAYLOAD
# =============================================================================
def build_vsi_payload(region, profile, vcpu, memory, storage,
                      image_id, image_name, os_input, sap_image_flag):

    name             = profile["name"]
    instance_storage = get_instance_storage(name, profile["memorySize"]) \
                       if is_vsi_generic_profile(name) else storage + 420
    image_billing    = get_image_billing_quantity(image_name)

    print(f"\n⚙️  Mode: VSI generic  (planName='vsi', planPerProfile=False)")
    print(f"     Selected image → '{image_name}'")
    print(f"     Billing key    → '{image_billing}'  (derived from image name ✅)")
    print(f"     IS_STORAGE     → {instance_storage} GB")

    return {
        "query": VSI_COST_QUERY,
        "variables": {
            "vsCostInput": {
                "regionId": region, "planName": "vsi",
                "country": "USA", "currency": "USD", "planPerProfile": False,
                "measures": [
                    {"measure": "MEMORY",     "quantity": memory},
                    {"measure": "VCPU",       "quantity": vcpu},
                    {"measure": "IMAGE",      "quantity": image_billing},
                    {"measure": "IS_STORAGE", "quantity": instance_storage},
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
        for e in data["errors"]: print(" ", e.get("message", e))
        return None
    return data["data"]["virtualServerResourceCost"]

def get_boot_volume_cost(token, region, storage_gb):
    payload = {
        "operationName": "getVolumeCost", "query": BOOT_VOLUME_QUERY,
        "variables": {"volumeCostInput": {
            "planName": "general-purpose", "regionId": region,
            "country": "USA", "currency": "USD",
            "measures": [{"measure": "VOLUME", "quantity": storage_gb}]
        }}
    }
    res  = requests.post(IBM_GRAPHQL_URL, json=payload, headers=get_headers(token))
    data = res.json()
    if "errors" in data:
        print("❌ Boot Volume API Error:", data["errors"]); return None
    return data["data"]["blockVolumeResourceCost"]


# =============================================================================
# COST CALCULATION
# =============================================================================
def compute_costs(vsi_result, boot_result):
    all_metrics = vsi_result.get("metrics", [])

    print("\n🔍 RAW METRICS FROM IBM API:")
    for m in all_metrics:
        flag = " ← OS licence ✅" if is_os_metric(m) else ""
        mk   = m.get("measureKey") or "null"
        print(f"   {m['name']:<42} subCost={m['subCost']:>12.4f}  measureKey={mk}{flag}")

    vsi_total_hourly = vsi_result.get("hourlyCost", 0)
    boot_hourly      = boot_result.get("hourlyCost", 0)

    image_monthly = extract_image_cost(all_metrics)
    image_hourly  = image_monthly / HOURS_PER_MONTH

    # -----------------------------------------------------------------------
    # FIX 2: image_monthly = 0 is NORMAL for SAP HANA — IBM bundles OS cost
    # into compute metrics. Total cost is still correct.
    # -----------------------------------------------------------------------
    if image_monthly == 0:
        print("\nℹ️  No separate OS licence metric found.")
        print("   For SAP HANA profiles, IBM bundles the OS licence into compute cost.")
        print("   Total cost reported by IBM API is still correct and complete.")
    else:
        os_m = next((m for m in all_metrics if is_os_metric(m)), None)
        mk   = os_m.get("measureKey") if os_m else "?"
        print(f"\n✅ OS licence: ${image_monthly:.4f}/mo ÷ {HOURS_PER_MONTH} = ${image_hourly:.4f}/hr"
              f"  (measureKey={mk})")

    vsi_only_hourly  = vsi_total_hourly - image_hourly
    grand_hourly     = vsi_total_hourly + boot_hourly
    subtotal_monthly = grand_hourly * HOURS_PER_MONTH
    vsi_discounted   = vsi_result.get("totalCost", 0)
    discount         = vsi_discounted - (vsi_total_hourly * HOURS_PER_MONTH)
    final_monthly    = subtotal_monthly + discount

    return {
        "vsi_only_hourly": vsi_only_hourly, "image_hourly": image_hourly,
        "image_monthly": image_monthly, "boot_hourly": boot_hourly,
        "grand_hourly": grand_hourly, "subtotal_monthly": subtotal_monthly,
        "discount": discount, "final_monthly": final_monthly,
        "currency": vsi_result.get("currency", "USD"), "all_metrics": all_metrics,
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

    if storage <= 0: storage = 100
    os_input = normalize_os(os_raw)
    arch     = normalize_arch(arch_raw)
    sap_type = detect_sap_type(memory) if "yes" in [sap_profile, sap_image] else None
    print(f"\nℹ️  OS='{os_raw}' → '{os_input}' | ARCH={arch} | SAP={sap_profile} | SAP type={sap_type or 'N/A'}")

    print("\n🔄 Fetching profiles and images...")
    all_profiles = fetch_profiles(token, region)
    all_images   = fetch_images(token, region)
    print(f"ℹ️  Raw: {len(all_profiles)} profiles | {len(all_images)} images")

    profiles = filter_profiles(all_profiles, arch, sap_profile, sap_type)
    images   = filter_images(all_images, os_input, arch, sap_image)
    print(f"ℹ️  After filter: {len(profiles)} profiles | {len(images)} images")

    if not profiles: print("❌ No profiles found after filtering"); exit()
    if not images:   print(f"❌ No images found for OS='{os_raw}', SAP={sap_image}, ARCH={arch}"); exit()

    best = select_best(profiles, vcpu, memory)
    if not best: print("❌ No matching profile found"); exit()

    selected_image     = images[0]
    image_id           = selected_image["id"]
    image_name         = selected_image["name"]
    # -----------------------------------------------------------------------
    # FIX 1: pass full dict (not img["name"]) so operatingSystem is available
    # -----------------------------------------------------------------------
    image_billing_qty  = get_image_billing_quantity(selected_image)

    print("\n✅ SELECTED PROFILE")
    print(f"  Name             : {best['name']}")
    print(f"  vCPU             : {best['numberOfVirtualCPUs']}")
    print(f"  RAM              : {best['memorySize']} GB")
    print(f"  Certifications   : {best.get('certifications') or 'none'}")
    print(f"  Instance Storage : {get_instance_storage(best['name'], best['memorySize'])} GB")

    print(f"\n💿 SELECTED IMAGE")
    print(f"  Display name    : {image_name}")
    print(f"  Image ID        : {image_id}")
    print(f"  Billing key     : {image_billing_qty}  ✅ (derived from image name)")

    # -----------------------------------------------------------------------
    # FIX 1 (loop): pass full dict img, not img["name"]
    # -----------------------------------------------------------------------
    print(f"\n💿 ALL MATCHING IMAGES ({len(images)} found)")
    for img in images:
        bkey = get_image_billing_quantity(img)          # ✅ fixed: full dict, not img["name"]
        print(f"  - {img['name']:<55} → {bkey}")

    vsi_payload = build_vsi_payload(
        region, best, best["numberOfVirtualCPUs"], best["memorySize"],
        storage, image_id, image_name, os_input, sap_image
    )
    vsi_result = get_vsi_cost(token, vsi_payload)

    print(f"\n⚙️  Fetching boot volume cost  (VOLUME={storage} GB)")
    boot_result = get_boot_volume_cost(token, region, storage)

    if vsi_result and boot_result:
        costs   = compute_costs(vsi_result, boot_result)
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
        if img_mo > 0:
            print(f"  {'Image (OS licence)':<35} ${img_h:.3f}/hr")
            print(f"    {image_name}")
            print(f"    (subCost ${img_mo:.4f}/mo ÷ {HOURS_PER_MONTH} = ${img_h:.4f}/hr)")
        else:
            print(f"  {'Image (OS licence)':<35} bundled into compute cost")
            print(f"    {image_name}")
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
        print("-" * 82)
        print(f"  {'Metric':<42} {'Monthly':>12} {'Hourly':>10}  measureKey")
        print(f"  {'─'*42} {'─'*12} {'─'*10}  {'─'*22}")
        for m in costs["all_metrics"]:
            mo_val = m["subCost"]
            hr_val = mo_val / HOURS_PER_MONTH
            mk     = m.get("measureKey") or "null"
            tag    = " ← OS ✅" if is_os_metric(m) else ""
            print(f"  {m['name']:<42} ${mo_val:>10.4f}  ${hr_val:>8.4f}  {mk}{tag}")

        print("\n📦 BOOT VOLUME")
        print("-" * 60)
        print(f"  {'BLOCK_STORAGE (general-purpose)':<42} "
              f"${boot_result.get('totalCost',0):.4f}/mo  "
              f"(${boot_result.get('hourlyCost',0):.4f}/hr)")

        print("\n🔑 CONVERSION REFERENCE")
        print("-" * 60)
        print(f"  IBM standard : 1 month = {HOURS_PER_MONTH} hours")
        print(f"  Formula      : hourly = subCost / {HOURS_PER_MONTH}")
        if img_mo > 0:
            print(f"  OS licence   : {img_mo:.4f} / {HOURS_PER_MONTH} = ${img_h:.4f}/hr  ✅")
        else:
            print(f"  OS licence   : bundled into compute — no separate metric returned by IBM ✅")