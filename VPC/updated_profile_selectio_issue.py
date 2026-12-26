import requests

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"


# -----------------------------
# FETCH PROFILES
# -----------------------------
def fetch_profiles(region, bss, ctx):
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
            params={"bss_account": bss, "account_context": ctx, "country": "IND"},
            headers={"Content-Type": "application/json"},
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


# -----------------------------
# FETCH IMAGES
# -----------------------------
def fetch_images(region, bss, ctx):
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
            params={"bss_account": bss, "account_context": ctx, "country": "USD"},
            headers={"Content-Type": "application/json"},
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


# -----------------------------
# HELPERS
# -----------------------------
def parse_range(val):
    val = val.strip()
    if "-" in val:
        a, b = val.split("-")
        return int(a), int(b)
    return int(val), int(val)


def get_ceiling(val, arr):
    arr = sorted(set(arr))
    for x in arr:
        if x >= val:
            return x
    return arr[-1]


# -----------------------------
# NORMALIZATION
# -----------------------------
def normalize_os(os_input):
    os_input = os_input.lower()

    if "ubuntu" in os_input:
        return "ubuntu"
    if "debian" in os_input:
        return "debian"
    if "red hat" in os_input or "rhel" in os_input:
        return "rhel"
    if "sles" in os_input or "suse" in os_input:
        return "sles"
    if "windows" in os_input:
        return "windows"
    if "fedora" in os_input:
        return "fedora"
    if "rocky" in os_input:
        return "rocky"
    if "centos" in os_input:
        return "centos"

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


# -----------------------------
# FILTERS
# -----------------------------
def filter_profiles(profiles, arch, sap_flag, sap_type):
    result = []

    for p in profiles:
        name = p["name"].lower()

        if arch == "s390x" and "z" not in name:
            continue
        if arch == "amd64" and "z" in name:
            continue

        if sap_flag == "yes":
            certs = p.get("certifications") or []
            if not any(c in ["SAP_HANA", "SAP_NETWEAVER"] for c in certs):
                continue

            if sap_type == "HANA" and "SAP_HANA" not in certs:
                continue
            if sap_type == "NETWEAVER" and "SAP_NETWEAVER" not in certs:
                continue

        result.append(p)

    return result


def filter_images(images, os_input, arch, sap_flag):
    result = []
    os_keyword = OS_DISPLAY_MAP.get(os_input)

    for img in images:
        name = img["name"].lower()
        os_info = img.get("operatingSystem") or {}
        display = os_info.get("displayName", "").lower()
        vendor  = os_info.get("vendor", "").lower()
        family  = os_info.get("family", "").lower()

        if arch == "s390x" and "s390x" not in name:
            continue
        if arch == "amd64" and "s390x" in name:
            continue

        if os_keyword:
            if not (os_keyword in display or os_keyword in vendor or os_keyword in family or os_keyword in name):
                continue

        if sap_flag == "yes":
            if "sap" not in name and "sap" not in display:
                continue
        else:
            if "sap" in name or "sap" in display:
                continue

        result.append(img)

    return result


# -----------------------------
# SAP TYPE
# -----------------------------
def detect_sap(ram):
    return "HANA" if ram >= 256 else "NETWEAVER"


# -----------------------------
# ✅ VARIANT PREFERENCE
# -----------------------------
def is_confidential(name):
    return "dc" in name.lower()


def select_preferred(candidates):
    for p in candidates:
        if not is_confidential(p["name"]):
            return p
    return candidates[0] if candidates else None


# -----------------------------
# ✅ FINAL SELECT LOGIC (UI MATCH)
# -----------------------------
def select_best(profiles, vcpu_input, ram_input):

    vcpu_values = sorted(set(p["numberOfVirtualCPUs"] for p in profiles))
    ram_values  = sorted(set(p["memorySize"] for p in profiles))

    vcpu_target = get_ceiling(vcpu_input, vcpu_values)
    ram_target  = get_ceiling(ram_input,  ram_values)

    print(f"\n🔧 Normalized → vCPU={vcpu_target}, RAM={ram_target}")

    # 1️⃣ Exact match
    candidates = [
        p for p in profiles
        if p["numberOfVirtualCPUs"] == vcpu_target and p["memorySize"] == ram_target
    ]
    if candidates:
        best = select_preferred(candidates)
        print(f"✅ Exact match → {best['name']}")
        return best

    # 2️⃣ RAM fallback
    print("🔁 Trying RAM fallback...")
    for r in ram_values:
        if r >= ram_target:
            candidates = [
                p for p in profiles
                if p["numberOfVirtualCPUs"] == vcpu_target and p["memorySize"] == r
            ]
            if candidates:
                best = select_preferred(candidates)
                print(f"✅ RAM fallback → {best['name']}")
                return best

    # 3️⃣ vCPU fallback
    print("🔁 Trying vCPU fallback...")
    for v in vcpu_values:
        if v >= vcpu_target:
            for r in ram_values:
                if r >= ram_target:
                    candidates = [
                        p for p in profiles
                        if p["numberOfVirtualCPUs"] == v and p["memorySize"] == r
                    ]
                    if candidates:
                        best = select_preferred(candidates)
                        print(f"✅ vCPU fallback → {best['name']}")
                        return best

    return None


# -----------------------------
# MAIN
# -----------------------------
if __name__ == "__main__":

    print("\n🌍 IBM Auto Selector\n")

    region     = input("Region: ").strip()
    vcpu, _    = parse_range(input("vCPU: "))
    ram, _     = parse_range(input("RAM (GB): "))

    sap_profile = input("SAP profile? (yes/no): ").strip().lower()
    sap_image   = input("SAP image?   (yes/no): ").strip().lower()

    os_raw   = input("OS: ").strip()
    os_input = normalize_os(os_raw)
    arch     = normalize_arch(input("Arch (amd64/s390x) [default: amd64]: ").strip() or "amd64")

    print(f"\nℹ️  OS='{os_raw}' → '{os_input}' | ARCH={arch}")

    sap_flag = "yes" if "yes" in [sap_profile, sap_image] else "no"
    sap_type = detect_sap(ram) if sap_flag == "yes" else None

    if sap_type:
        print(f"ℹ️  SAP type: {sap_type}")

    bss = "b75a64ab8dd94659a6d40eefc1229198"
    ctx = "a:" + bss

    profiles = fetch_profiles(region, bss, ctx)
    images   = fetch_images(region, bss, ctx)

    print(f"\nℹ️  Profiles fetched: {len(profiles)} | Images fetched: {len(images)}")

    profiles = filter_profiles(profiles, arch, sap_flag, sap_type)
    images   = filter_images(images, os_input, arch, sap_flag)

    print(f"ℹ️  After filter → Profiles: {len(profiles)} | Images: {len(images)}")

    if not profiles:
        print("❌ No profiles found after filtering")
        exit()

    best = select_best(profiles, vcpu, ram)

    if best:
        print("\n✅ BEST PROFILE MATCH")
        print(best)

        if images:
            print(f"\n💿 Matching Images ({len(images)} found):")
            for img in images:
                print(" -", img["name"])
        else:
            print(f"\n⚠️ No images found for OS='{os_raw}'")
    else:
        print("❌ No matching profile found")