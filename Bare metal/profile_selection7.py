import requests

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"


# =========================================================
# FETCH PROFILES
# =========================================================
def fetch_profiles(region):
    query = """
    query ($filter: ManagedResourcesFilter) {
      bareMetalProfiles(filter: $filter) {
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
        json={"query": query, "variables": {"filter": {"regionID": region}}},
        timeout=30
    )
    return res.json().get("data", {}).get("bareMetalProfiles", {}).get("nodes", [])


# =========================================================
# FETCH IMAGES
# =========================================================
def fetch_images(region):
    query = """
    query ($pagination: TokenPaginationInput, $filter: ImageFilter) {
      images(pagination: $pagination, filter: $filter) {
        nodes {
          id
          name
          architecture
          operatingSystem {
            displayName
          }
          allowedUse {
            bareMetalServer
          }
        }
      }
    }
    """
    res = requests.post(
        IBM_GRAPHQL_URL,
        json={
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
    return res.json().get("data", {}).get("images", {}).get("nodes", [])


# =========================================================
# 🔥 FETCH ONLY SERVER COST (MAIN FIX)
# =========================================================
def fetch_server_cost(profile_id, region, cores, sockets, os_name):

    query = """
    query getBMCost($bmCostInput: CalculateBareMetalCostInput!) {
      bareMetalResourceCost(input: $bmCostInput) {
        metrics {
          name
          hourlyCost
        }
      }
    }
    """

    variables = {
        "bmCostInput": {
            "regionId": region,
            "planName": profile_id,
            "measures": [
                {"measure": "BARE_METAL_INSTANCE", "quantity": 1},
                {"measure": "NumberOfCores", "quantity": cores},
                {"measure": "NumberOfSockets", "quantity": sockets},
                {"measure": "IMAGE", "quantity": os_name},
                {"measure": "Bandwidth", "quantity": 100000},
            ],
            "country": "USA",
            "currency": "USD"
        }
    }

    try:
        res = requests.post(
            IBM_GRAPHQL_URL,
            json={
                "operationName": "getBMCost",
                "query": query,
                "variables": variables
            },
            timeout=20
        )

        data = res.json().get("data", {}).get("bareMetalResourceCost")

        if not data:
            return float("inf")

        # 🔥 ONLY SERVER COST
        for metric in data.get("metrics", []):
            if metric["name"] == "BARE_METAL_SERVER_HOURS":
                return float(metric["hourlyCost"])

    except Exception as e:
        print(f"⚠️ Price error: {e}")

    return float("inf")


# =========================================================
# HELPERS
# =========================================================
def ceiling(val, arr):
    arr = sorted(set(arr))
    for x in arr:
        if x >= val:
            return x
    return arr[-1]


def normalize_os(os_input):
    os_input = os_input.lower()
    if "ubuntu" in os_input: return "ubuntu"
    if "rhel" in os_input or "red hat" in os_input: return "rhel"
    if "windows" in os_input: return "windows"
    if "suse" in os_input: return "sles"
    return "linux"


def normalize_arch(a):
    return "s390x" if a.lower() in ["s390x", "z"] else "amd64"


OS_MAP = {
    "ubuntu": "ubuntu",
    "rhel": "red hat",
    "windows": "windows",
    "sles": "suse"
}


# =========================================================
# FILTERS
# =========================================================
def filter_profiles(profiles, sap):
    if not sap:
        return profiles
    return [
        p for p in profiles
        if any("sap" in str(c).lower() for c in (p.get("certifications") or []))
    ]


def filter_images(images, os_key, arch, sap):

    keyword = OS_MAP.get(os_key)
    result = []

    for img in images:
        name = img["name"].lower()
        arch_img = img["architecture"]
        display = (img.get("operatingSystem") or {}).get("displayName", "").lower()

        # ARCH
        if arch == "amd64" and "s390x" in arch_img:
            continue
        if arch == "s390x" and "s390x" not in arch_img:
            continue

        # OS
        if keyword and keyword not in name and keyword not in display:
            continue

        # SAP
        if sap:
            if "sap" not in name and "sap" not in display:
                continue
        else:
            if "sap" in name or "sap" in display:
                continue

        # Bare metal support
        if not (img.get("allowedUse") or {}).get("bareMetalServer"):
            continue

        result.append(img)

    return result


# =========================================================
# SAP PRIORITY (HANA FIRST)
# =========================================================
def sort_sap_images(images):
    def rank(img):
        name = img["name"].lower()
        if "hana" in name:
            return 0
        elif "application" in name:
            return 1
        return 2
    return sorted(images, key=rank)


# =========================================================
# PROFILE SELECTION
# =========================================================
def select_profiles(profiles, vcpu, ram):

    v_list = sorted(set(p["numberOfVirtualCPUs"] for p in profiles))
    r_list = sorted(set(p["memorySize"] for p in profiles))

    v = ceiling(vcpu, v_list)
    r = ceiling(ram, r_list)

    print(f"\n🎯 Normalized → vCPU={v}, RAM={r}")

    matches = [
        p for p in profiles
        if p["numberOfVirtualCPUs"] == v and p["memorySize"] == r
    ]

    if matches:
        return matches

    # fallback RAM
    for rr in r_list:
        if rr >= r:
            matches = [
                p for p in profiles
                if p["numberOfVirtualCPUs"] == v and p["memorySize"] == rr
            ]
            if matches:
                return matches

    return []


# =========================================================
# CORE CALCULATION
# =========================================================
def infer_cores(profile):
    return max(1, profile["numberOfVirtualCPUs"] // 2)


# =========================================================
# BEST PROFILE (SERVER COST ONLY)
# =========================================================
def choose_best(profiles, region, os_name):

    best = None
    best_cost = float("inf")

    print("\n💰 Server Cost (UI Matching):\n")

    for p in profiles:
        cores = infer_cores(p)
        cost = fetch_server_cost(p["id"], region, cores, 2, os_name)

        print(f"{p['id']} → {cost:.4f}/hr")

        if cost < best_cost:
            best_cost = cost
            best = p

    return best


# =========================================================
# MAIN
# =========================================================
if __name__ == "__main__":

    print("\n🖥️ IBM Bare Metal FINAL Selector (Server Cost Only)\n")

    region = input("Region: ")
    vcpu = int(input("vCPU: "))
    ram = int(input("RAM: "))

    sap_profile = input("SAP profile? (y/n): ").lower() == "y"
    sap_os = input("SAP OS? (y/n): ").lower() == "y"

    os_key = normalize_os(input("Enter OS: "))
    arch = normalize_arch(input("Arch: ") or "amd64")

    profiles = fetch_profiles(region)
    images = fetch_images(region)

    profiles = filter_profiles(profiles, sap_profile)
    images = filter_images(images, os_key, arch, sap_os)

    if sap_os:
        images = sort_sap_images(images)

    os_name = "other"
    if images:
        os_name = (images[0].get("operatingSystem") or {}).get("displayName", "other")

    selected = select_profiles(profiles, vcpu, ram)

    best = choose_best(selected, region, os_name)

    print("\n✅ FINAL PROFILE\n")
    print(best)

    print("\n💿 Matching Images:")
    for img in images[:5]:
        print(" -", img["name"])