import requests
import os
from dotenv import load_dotenv

load_dotenv()

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"
IBM_IAM_URL     = "https://iam.cloud.ibm.com/identity/token"
IBM_CATALOG_URL = "https://globalcatalog.cloud.ibm.com/api/v1"

# -----------------------------
# ENV CONFIG
# -----------------------------
API_KEY = os.getenv("IBM_CLOUD_API_KEY", "").strip()
BSS     = os.getenv("IBM_BSS", "b75a64ab8dd94659a6d40eefc1229198").strip()
CTX     = os.getenv("IBM_CTX", "a:b75a64ab8dd94659a6d40eefc1229198").strip()
PARAMS  = {"bss_account": BSS, "account_context": CTX, "country": "IND"}


# ═══════════════════════════════════════════════════
# GET IAM TOKEN FROM API KEY
# ═══════════════════════════════════════════════════
def get_iam_token():
    if not API_KEY:
        print("❌ IBM_CLOUD_API_KEY not set in .env")
        exit(1)
    print("🔐 Fetching IAM token from API key...")
    try:
        res = requests.post(
            IBM_IAM_URL,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data={
                "grant_type": "urn:ibm:params:oauth:grant-type:apikey",
                "apikey": API_KEY
            },
            timeout=15
        )
        data = res.json()
        token = data.get("access_token")
        if not token:
            print("❌ Failed to get IAM token:", data)
            exit(1)
        print("✅ IAM token obtained successfully")
        return f"Bearer {token}"
    except Exception as e:
        print("❌ IAM Token Error:", e)
        exit(1)


# ═══════════════════════════════════════════════════
# LOOK UP plan_id FROM IBM GLOBAL CATALOG
# ═══════════════════════════════════════════════════
def fetch_plan_id(profile_name, auth_header):
    """
    IBM billing API requires a UUID plan_id from the Global Catalog.
    Strategy:
      1. GET /api/v1/{profile_name}  → direct lookup by name (fastest)
      2. Search catalog for is.instance parent → list child plans
      3. Return None if both fail (caller will use name as fallback)
    """
    headers = {
        "Authorization": auth_header,
        "Accept":        "application/json"
    }

    # ── Strategy 1: Direct lookup by profile name ──────────────────
    # IBM catalog often allows direct GET by name for VPC profiles
    try:
        url = f"{IBM_CATALOG_URL}/{profile_name}"
        res = requests.get(
            url,
            params={"account": BSS, "complete": "true"},
            headers=headers,
            timeout=15
        )
        if res.status_code == 200:
            data = res.json()
            plan_id = data.get("id")
            if plan_id:
                print(f"✅ plan_id (direct lookup): {plan_id}")
                return plan_id
        else:
            print(f"   Direct lookup → HTTP {res.status_code} (trying parent search...)")
    except Exception as e:
        print(f"   Direct lookup error: {e}")

    # ── Strategy 2: Search for is.instance parent → list children ──
    try:
        # Search for the VPC virtual server service entry
        res = requests.get(
            IBM_CATALOG_URL,
            params={
                "q":       "name:is.instance",
                "account": BSS,
                "limit":   10,
                "include": "id,name,kind,children_url"
            },
            headers=headers,
            timeout=15
        )

        if res.status_code != 200:
            print(f"   Catalog search → HTTP {res.status_code}: {res.text[:200]}")
            return None

        resources = res.json().get("resources", [])
        parent_id = None

        for r in resources:
            name = r.get("name", "")
            kind = r.get("kind", "")
            if name == "is.instance" or (kind == "service" and "instance" in name.lower()):
                parent_id = r.get("id")
                print(f"   Found parent: name={name} id={parent_id}")
                break

        if not parent_id:
            print(f"   ⚠️  is.instance not found in catalog search results")
            print(f"   Results: {[r.get('name') for r in resources]}")
            return None

        # List child plans of is.instance
        res2 = requests.get(
            f"{IBM_CATALOG_URL}/{parent_id}/children",
            params={"kind": "plan", "account": BSS, "limit": 500},
            headers=headers,
            timeout=15
        )

        if res2.status_code != 200:
            print(f"   Children lookup → HTTP {res2.status_code}: {res2.text[:200]}")
            return None

        plans = res2.json().get("resources", [])
        print(f"   Found {len(plans)} child plans in catalog")

        for plan in plans:
            if plan.get("name") == profile_name:
                plan_id = plan.get("id")
                print(f"✅ plan_id (parent search): {plan_id}")
                return plan_id

        print(f"   ⚠️  Profile '{profile_name}' not found among {len(plans)} plans")
        return None

    except Exception as e:
        print(f"   Catalog search error: {e}")
        return None


# ═══════════════════════════════════════════════════
# FETCH PROFILES
# ═══════════════════════════════════════════════════
def fetch_profiles(region, auth_header):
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
    try:
        res = requests.post(
            IBM_GRAPHQL_URL,
            params=PARAMS,
            headers={"Content-Type": "application/json", "Authorization": auth_header},
            json={
                "operationName": "provisionVSFetchSizeData",
                "query": query,
                "variables": {"filter": {"regionID": region}}
            },
            timeout=30
        )
        data = res.json()
        if "errors" in data:
            print("❌ Profile API Error:", data["errors"])
            return []
        return data["data"]["flavors"]["nodes"]
    except Exception as e:
        print("❌ Profile Fetch Error:", e)
        return []


# ═══════════════════════════════════════════════════
# FETCH IMAGES
# ═══════════════════════════════════════════════════
def fetch_images(region, auth_header):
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
    try:
        res = requests.post(
            IBM_GRAPHQL_URL,
            params=PARAMS,
            headers={"Content-Type": "application/json", "Authorization": auth_header},
            json={
                "operationName": "provisionVSFetchImages",
                "query": query,
                "variables": {
                    "pagination": {"limit": -1},
                    "filter": {
                        "regionID": region,
                        "status": "available,partially_available",
                        "ownerType": "provider"
                    }
                }
            },
            timeout=30
        )
        data = res.json()
        if "errors" in data:
            print("❌ Image API Error:", data["errors"])
            return []
        return data["data"]["images"]["nodes"]
    except Exception as e:
        print("❌ Image Fetch Error:", e)
        return []


# ═══════════════════════════════════════════════════
# FETCH COST
# ═══════════════════════════════════════════════════
def fetch_cost(region, profile_name, vcpu, ram, image_id, auth_header):

    # ── Look up real plan_id from IBM Global Catalog ──
    print("🔍 Looking up plan_id from IBM catalog...")
    plan_id = fetch_plan_id(profile_name, auth_header)

    if not plan_id:
        print(f"⚠️  plan_id not found — using profile name as fallback: {profile_name}")
        plan_id = profile_name

    print(f"   Using plan_id: {plan_id}")

    query = """
    query getVSICost($vsCostInput: CalculateVirtualServerCostInput!) {
      virtualServerResourceCost(input: $vsCostInput) {
        basePrice
        discountRatio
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
          measureKey
          __typename
        }
        __typename
      }
    }
    """

    payload = {
        "operationName": "getVSICost",
        "query": query,
        "variables": {
            "vsCostInput": {
                "regionId":       region,
                "planName":       profile_name,
                "plan_id":        plan_id,
                "country":        "USA",
                "currency":       "USD",
                "planPerProfile": True,
                "measures": [
                    {"measure": "MEMORY",                "quantity": int(ram)},
                    {"measure": "VCPU",                  "quantity": int(vcpu)},
                    {"measure": "IMAGE",                 "quantity": image_id},
                    {"measure": "IS_STORAGE",            "quantity": 100},
                    {"measure": "INSTANCE_MULTI_TENANT", "quantity": 1}
                ]
            }
        }
    }

    try:
        res = requests.post(
            IBM_GRAPHQL_URL,
            params=PARAMS,
            headers={"Content-Type": "application/json", "Authorization": auth_header},
            json=payload,
            timeout=30
        )

        # Debug: show raw status + first 300 chars if not JSON
        if res.status_code != 200:
            print(f"❌ Cost API HTTP {res.status_code}: {res.text[:300]}")
            return None

        try:
            data = res.json()
        except Exception:
            print(f"❌ Cost API returned non-JSON (HTTP {res.status_code}):")
            print(res.text[:400])
            return None

        if "errors" in data:
            print("❌ Cost API Error:", data["errors"])
            return None

        cost_data = data["data"]["virtualServerResourceCost"]
        metrics   = cost_data.get("metrics") or []

        print(f"   Metrics received: {len(metrics)}")
        for m in metrics:
            print(f"   → {m.get('name')}: subCost={m.get('subCost')}")

        hourly_instance = 0.0
        hourly_image    = 0.0
        hourly_storage  = 0.0

        for m in metrics:
            name     = (m.get("name") or "").upper()
            sub_cost = float(m.get("subCost") or 0.0)

            if "INSTANCE_HOURS" in name:
                hourly_instance += sub_cost / 730
            elif any(k in name for k in ["RHEL", "SLES", "WINDOWS", "IMAGE", "OS"]):
                hourly_image += sub_cost / 730
            elif any(k in name for k in ["STORAGE", "VOLUME", "DISK"]):
                hourly_storage += sub_cost / 730

        # Fallback: no metrics matched → use total hourlyCost
        if hourly_instance == 0.0 and hourly_image == 0.0 and hourly_storage == 0.0:
            hourly_instance = float(cost_data.get("hourlyCost") or 0.0)
            print(f"   (No metric match — using hourlyCost fallback: {hourly_instance})")

        hourly_total = hourly_instance + hourly_image + hourly_storage

        return {
            "hourly_instance":  hourly_instance,
            "hourly_image":     hourly_image,
            "hourly_storage":   hourly_storage,
            "hourly_total":     hourly_total,
            "monthly_instance": hourly_instance * 730,
            "monthly_image":    hourly_image    * 730,
            "monthly_storage":  hourly_storage  * 730,
            "monthly_total":    hourly_total    * 730,
            "currency":         cost_data.get("currency", "USD"),
        }

    except Exception as e:
        print("❌ Cost Fetch Error:", e)
        return None


# ═══════════════════════════════════════════════════
# HELPERS
# ═══════════════════════════════════════════════════
def parse_range(val):
    val = val.strip()
    if "-" in val:
        a, b = val.split("-", 1)
        return int(a), int(b)
    return int(val), int(val)


def get_ceiling(val, arr):
    arr = sorted(set(arr))
    for x in arr:
        if x >= val:
            return x
    return arr[-1]


# ═══════════════════════════════════════════════════
# NORMALIZATION
# ═══════════════════════════════════════════════════
def normalize_os(os_input):
    s = os_input.lower()
    if "ubuntu"  in s: return "ubuntu"
    if "debian"  in s: return "debian"
    if "red hat" in s or "rhel" in s: return "rhel"
    if "sles"    in s or "suse" in s: return "sles"
    if "windows" in s: return "windows"
    if "fedora"  in s: return "fedora"
    if "rocky"   in s: return "rocky"
    if "centos"  in s: return "centos"
    return "linux"


def normalize_arch(a):
    return "s390x" if a.lower() in ["s390x", "z"] else "amd64"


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


# ═══════════════════════════════════════════════════
# FILTERS
# ═══════════════════════════════════════════════════
def filter_profiles(profiles, arch, sap_flag, sap_type):
    result = []
    for p in profiles:
        name  = p["name"].lower()
        certs = p.get("certifications") or []

        if arch == "s390x" and "z" not in name: continue
        if arch == "amd64" and "z" in name:     continue

        if sap_flag == "yes":
            if not any(c in ["SAP_HANA", "SAP_NETWEAVER"] for c in certs):
                continue
            if sap_type == "HANA"      and "SAP_HANA"      not in certs: continue
            if sap_type == "NETWEAVER" and "SAP_NETWEAVER"  not in certs: continue

        result.append(p)
    return result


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
        if arch == "amd64" and "s390x" in name:     continue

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


# ═══════════════════════════════════════════════════
# SAP TYPE DETECTION
# ═══════════════════════════════════════════════════
def detect_sap_type(ram):
    return "HANA" if ram >= 256 else "NETWEAVER"


# ═══════════════════════════════════════════════════
# BEST PROFILE SELECTION  (mirrors IBM UI logic)
# ═══════════════════════════════════════════════════
def select_best(profiles, vcpu_input, ram_input):
    vcpu_values = sorted(set(p["numberOfVirtualCPUs"] for p in profiles))
    ram_values  = sorted(set(p["memorySize"]          for p in profiles))

    vcpu_target = get_ceiling(vcpu_input, vcpu_values)
    ram_target  = get_ceiling(ram_input,  ram_values)

    print(f"\n🔧 Normalized → vCPU={vcpu_target}, RAM={ram_target} GB")

    # 1️⃣ Exact match
    for p in profiles:
        if p["numberOfVirtualCPUs"] == vcpu_target and p["memorySize"] == ram_target:
            print("✅ Exact match found")
            return p

    # 2️⃣ Increase RAM, keep vCPU
    print("🔁 Trying RAM fallback...")
    for r in ram_values:
        if r >= ram_target:
            for p in profiles:
                if p["numberOfVirtualCPUs"] == vcpu_target and p["memorySize"] == r:
                    print(f"✅ RAM fallback → {vcpu_target} vCPU / {r} GB")
                    return p

    # 3️⃣ Increase vCPU, then RAM
    print("🔁 Trying vCPU fallback...")
    for v in vcpu_values:
        if v >= vcpu_target:
            for r in ram_values:
                for p in profiles:
                    if p["numberOfVirtualCPUs"] == v and p["memorySize"] == r:
                        print(f"✅ vCPU fallback → {v} vCPU / {r} GB")
                        return p

    return None


# ═══════════════════════════════════════════════════
# PRINT COST BREAKDOWN
# ═══════════════════════════════════════════════════
def print_cost_breakdown(profile, image, costs):
    print()
    print("═" * 57)
    print("💰  COST BREAKDOWN")
    print("═" * 57)
    print(f"  Profile      : {profile['name']}")
    print(f"  vCPU / RAM   : {profile['numberOfVirtualCPUs']} vCPU / {profile['memorySize']} GB")
    print(f"  Image        : {image['name']}")
    print("─" * 57)
    print(f"  {'Component':<28} {'Hourly':>8}    {'Monthly':>10}")
    print("─" * 57)
    print(f"  {'Virtual Server Instance':<28} ${costs['hourly_instance']:>7.4f}    ${costs['monthly_instance']:>10.4f}")
    print(f"  {'Image (OS Licensing)':<28} ${costs['hourly_image']:>7.4f}    ${costs['monthly_image']:>10.4f}")
    print(f"  {'Boot Volume':<28} ${costs['hourly_storage']:>7.4f}    ${costs['monthly_storage']:>10.4f}")
    print("─" * 57)
    print(f"  {'TOTAL':<28} ${costs['hourly_total']:>7.4f}    ${costs['monthly_total']:>10.4f}")
    print("═" * 57)


# ═══════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════
if __name__ == "__main__":

    print("\n🌍 IBM Auto Selector\n")

    iam_token = get_iam_token()

    region      = input("\nRegion (e.g. us-south): ").strip()
    vcpu, _     = parse_range(input("vCPU: "))
    ram, _      = parse_range(input("RAM (GB): "))
    sap_profile = input("SAP profile? (yes/no): ").strip().lower()
    sap_image   = input("SAP image?   (yes/no): ").strip().lower()
    os_raw      = input("OS (e.g. red hat / ubuntu / windows): ").strip()
    arch_raw    = input("Arch (amd64/s390x) [default: amd64]: ").strip() or "amd64"

    os_norm  = normalize_os(os_raw)
    arch     = normalize_arch(arch_raw)
    sap_flag = "yes" if "yes" in [sap_profile, sap_image] else "no"
    sap_type = detect_sap_type(ram) if sap_flag == "yes" else None

    print(f"\nℹ️  OS='{os_raw}' → '{os_norm}' | ARCH={arch}")
    if sap_type:
        print(f"ℹ️  SAP type detected: {sap_type}")

    print("\n🔄 Fetching profiles and images...")
    all_profiles = fetch_profiles(region, iam_token)
    all_images   = fetch_images(region, iam_token)
    print(f"ℹ️  Profiles fetched: {len(all_profiles)} | Images fetched: {len(all_images)}")

    profiles = filter_profiles(all_profiles, arch, sap_profile, sap_type)
    images   = filter_images(all_images, os_norm, arch, sap_image)
    print(f"ℹ️  After filter → Profiles: {len(profiles)} | Images: {len(images)}")

    if not profiles:
        print("❌ No profiles found after filtering. Exiting.")
        exit(1)

    best = select_best(profiles, vcpu, ram)

    if not best:
        print("❌ No matching profile found. Exiting.")
        exit(1)

    print("\n✅ BEST PROFILE MATCH")
    print(f"   Name   : {best['name']}")
    print(f"   vCPU   : {best['numberOfVirtualCPUs']}")
    print(f"   RAM    : {best['memorySize']} GB")
    print(f"   Family : {best.get('family', 'N/A')}")
    certs = best.get("certifications") or []
    if certs:
        print(f"   Certs  : {', '.join(certs)}")

    if images:
        print(f"\n💿 Matching Images ({len(images)} found):")
        for img in images:
            print(f"   - {img['name']}")
    else:
        print(f"\n⚠️  No images found for OS='{os_raw}', SAP={sap_image}, ARCH={arch}")

    best_image = images[0] if images else None

    if best_image:
        print(f"\n🔄 Fetching cost → profile={best['name']} | image={best_image['name']} ...")
        costs = fetch_cost(
            region       = region,
            profile_name = best["name"],
            vcpu         = best["numberOfVirtualCPUs"],
            ram          = best["memorySize"],
            image_id     = best_image["id"],
            auth_header  = iam_token
        )
        if costs:
            print_cost_breakdown(best, best_image, costs)
        else:
            print("⚠️  Could not retrieve cost data.")
    else:
        print("⚠️  Skipping cost — no matching image found.")