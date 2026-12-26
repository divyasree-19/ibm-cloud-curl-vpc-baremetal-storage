import requests
from collections import defaultdict

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"


def fetch_os_list(region_id, bss_account, account_context):
    query = """
    query provisionVSFetchImages($pagination: TokenPaginationInput, $filter: ImageFilter) {
      images(pagination: $pagination, filter: $filter) {
        nodes {
          name
          operatingSystem {
            id
            osName: name
            version
            architecture
            description
            family
            vendor
            displayName
          }
        }
      }
    }
    """

    variables = {
        "pagination": {"limit": -1},
        "filter": {
            "regionID": region_id,
            "status": "available,partially_available",
            "ownerType": "provider"
        }
    }

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json"
    }

    params = {
        "bss_account": bss_account,
        "account_context": account_context,
        "country": "IND"
    }

    response = requests.post(
        IBM_GRAPHQL_URL,
        json={
            "operationName": "provisionVSFetchImages",
            "query": query,
            "variables": variables
        },
        headers=headers,
        params=params
    )

    data = response.json()

    if "errors" in data:
        print("❌ GraphQL Error:", data["errors"])
        return {}, {}

    nodes = data["data"]["images"]["nodes"]

    # Separate maps
    amd64_map = defaultdict(list)
    s390x_map = defaultdict(list)

    for node in nodes:
        os_info = node.get("operatingSystem")
        image_name = node.get("name", "").lower()

        if not os_info:
            continue

        display = (
            os_info.get("displayName")
            or os_info.get("vendor")
            or os_info.get("family")
            or os_info.get("osName")
        )

        version = os_info.get("version", "")

        if not display:
            continue

        key = display.strip()

        entry = {
            "image_name": node.get("name", ""),
            "version": version
        }

        # 🔥 ARCHITECTURE SPLIT
        if "s390x" in image_name:
            s390x_map[key].append(entry)
        else:
            amd64_map[key].append(entry)

    return dict(sorted(amd64_map.items())), dict(sorted(s390x_map.items()))


# -----------------------------
# PRINT FUNCTION
# -----------------------------
def print_os_map(title, os_map):
    print(f"\n🖥️  {title}")
    print(f"{'─' * 70}")

    os_counter = 1
    for display_name, images in os_map.items():
        print(f"\n{os_counter}. {display_name} ({len(images)} image{'s' if len(images) > 1 else ''})")
        for i, img in enumerate(images, start=1):
            print(f"      {i}. {img['image_name']:<55} {img['version']}")
        os_counter += 1

    print(f"\n{'─' * 70}")
    print(f"✅ Total OS groups : {len(os_map)}")
    print(f"✅ Total images    : {sum(len(v) for v in os_map.values())}")


# -----------------------------
# MAIN
# -----------------------------
if __name__ == "__main__":

    print("\n🌍 IBM OS Listing (Architecture Aware)\n")

    # 🔥 Dynamic region input
    region = input("Enter region (e.g. in-che, us-south): ").strip()

    bss_account = "b75a64ab8dd94659a6d40eefc1229198"
    account_context = "a:b75a64ab8dd94659a6d40eefc1229198"

    amd64_map, s390x_map = fetch_os_list(region, bss_account, account_context)

    # ✅ Intel x86 (default UI view)
    print_os_map(f"Intel x86 (amd64) OS in region: {region}", amd64_map)

    # ✅ IBM Z (only if exists)
    if s390x_map:
        print_os_map(f"IBM Z (s390x) OS in region: {region}", s390x_map)
    else:
        print(f"\nℹ️  No IBM Z (s390x) images available in region: {region}")