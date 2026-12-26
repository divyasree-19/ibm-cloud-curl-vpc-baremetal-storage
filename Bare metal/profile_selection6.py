import requests

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"


# =========================================================
# FETCH BARE METAL PROFILES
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

    try:
        res = requests.post(
            IBM_GRAPHQL_URL,
            json={
                "query": query,
                "variables": {"filter": {"regionID": region}}
            },
            timeout=30
        )

        data = res.json()
        return data.get("data", {}).get("bareMetalProfiles", {}).get("nodes", [])

    except Exception as e:
        print("❌ Profile Fetch Error:", e)
        return []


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
            family
            vendor
          }
          allowedUse {
            bareMetalServer
          }
        }
      }
    }
    """

    try:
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

        data = res.json()
        return data.get("data", {}).get("images", {}).get("nodes", [])

    except Exception as e:
        print("❌ Image Fetch Error:", e)
        return []


# =========================================================
# PRICE FETCH
# =========================================================
def fetch_price(profile_id, region):
    query = """
    query ($region: String!) {
      bareMetalServerPrices(region: $region) {
        profileName
        hourlyPrice
      }
    }
    """

    try:
        res = requests.post(
            IBM_GRAPHQL_URL,
            json={"query": query, "variables": {"region": region}},
            timeout=20
        )

        prices = res.json().get("data", {}).get("bareMetalServerPrices", [])

        for p in prices:
            if p["profileName"] == profile_id:
                return float(p["hourlyPrice"])

    except Exception:
        pass

    return float("inf")


# =========================================================
# HELPERS
# =========================================================
def parse_range(val):
    if "-" in val:
        a, b = val.split("-")
        return int(a), int(b)
    return int(val), int(val)


def ceiling(val, arr):
    arr = sorted(set(arr))
    for x in arr:
        if x >= val:
            return x
    return arr[-1]


# =========================================================
# NORMALIZATION
# =========================================================
def normalize_os(os_input):
    os_input = os_input.lower()

    if "ubuntu" in os_input:
        return "ubuntu"
    if "rhel" in os_input or "red hat" in os_input:
        return "rhel"
    if "windows" in os_input:
        return "windows"
    if "suse" in os_input:
        return "sles"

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
# FILTER PROFILES
# =========================================================
def filter_profiles(profiles, sap):
    if not sap:
        return profiles

    return [
        p for p in profiles
        if any("sap" in str(c).lower() for c in (p.get("certifications") or []))
    ]


# =========================================================
# FILTER IMAGES
# =========================================================
def filter_images(images, os_key, arch, sap):

    keyword = OS_MAP.get(os_key)
    result = []

    for img in images:
        name = img.get("name", "").lower()
        arch_img = img.get("architecture", "")
        os_info = img.get("operatingSystem") or {}
        display = os_info.get("displayName", "").lower()

        # Architecture
        if arch == "amd64" and "s390x" in arch_img:
            continue
        if arch == "s390x" and "s390x" not in arch_img:
            continue

        # OS
        if keyword and keyword not in display and keyword not in name:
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
# PROFILE SELECTION (SMART FALLBACK)
# =========================================================
def select_profiles(profiles, vcpu, ram):

    v_list = sorted(set(p["numberOfVirtualCPUs"] for p in profiles))
    r_list = sorted(set(p["memorySize"] for p in profiles))

    v = ceiling(vcpu, v_list)
    r = ceiling(ram, r_list)

    print(f"\n🎯 Normalized → vCPU={v}, RAM={r}")

    # exact
    matches = [
        p for p in profiles
        if p["numberOfVirtualCPUs"] == v and p["memorySize"] == r
    ]

    if matches:
        print(f"✅ Exact matches: {len(matches)}")
        return matches

    # RAM fallback
    print("🔁 RAM fallback...")
    for rr in r_list:
        if rr >= r:
            matches = [
                p for p in profiles
                if p["numberOfVirtualCPUs"] == v and p["memorySize"] == rr
            ]
            if matches:
                print(f"✅ {v}x{rr}")
                return matches

    # vCPU fallback
    print("🔁 vCPU fallback...")
    for vv in v_list:
        if vv >= v:
            for rr in r_list:
                matches = [
                    p for p in profiles
                    if p["numberOfVirtualCPUs"] == vv and p["memorySize"] == rr
                ]
                if matches:
                    print(f"✅ {vv}x{rr}")
                    return matches

    return []


# =========================================================
# RANKING (🔥 MAIN FIX)
# =========================================================
def rank_profile(p):
    name = p["id"]

    if "de-metal" in name:
        return 3
    if "d-metal" in name:
        return 2
    return 1


# =========================================================
# BEST PROFILE
# =========================================================
def choose_best(profiles, region):

    print("\n💰 Price Check:\n")

    best = None
    best_price = float("inf")

    for p in profiles:
        price = fetch_price(p["id"], region)
        print(f"{p['id']} → {price}")

        if price < best_price:
            best_price = price
            best = p

    # If pricing not available
    if best_price == float("inf"):
        print("\n⚠️ Pricing unavailable → using smart ranking")

        profiles.sort(key=rank_profile)
        return profiles[0]

    print(f"\n🏆 Cheapest: {best['id']} @ {best_price}")
    return best


# =========================================================
# MAIN
# =========================================================
if __name__ == "__main__":

    print("\n🖥️ IBM Bare Metal + OS Selector\n")

    region = input("Region: ")
    vcpu, _ = parse_range(input("vCPU: "))
    ram, _ = parse_range(input("RAM: "))

    sap_profile = input("SAP for profile? (y/n): ").lower() == "y"
    sap_os = input("SAP for OS? (y/n): ").lower() == "y"

    os_raw = input("Enter OS: ")
    os_key = normalize_os(os_raw)

    arch = normalize_arch(input("Arch (amd64/s390x): ") or "amd64")

    profiles = fetch_profiles(region)
    images = fetch_images(region)

    print(f"\n📦 Profiles: {len(profiles)} | Images: {len(images)}")

    profiles = filter_profiles(profiles, sap_profile)
    images = filter_images(images, os_key, arch, sap_os)

    if not profiles:
        print("❌ No profiles found")
        exit()

    selected = select_profiles(profiles, vcpu, ram)

    if not selected:
        print("❌ No matching profile")
        exit()

    best = choose_best(selected, region)

    print("\n✅ FINAL PROFILE")
    print(best)

    print(f"\n💿 Matching Images ({len(images)})")
    for img in images[:10]:
        print(" -", img["name"])