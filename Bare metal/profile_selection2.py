'''
os fetching
'''

import requests

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"


def fetch_images(
    region_id,
    status="available,partially_available",
    owner_type="provider",
    limit=-1
):
    query = """
    query provisionVSFetchImages($pagination: TokenPaginationInput, $filter: ImageFilter) {
      images(pagination: $pagination, filter: $filter) {
        nodes {
          id
          name
          visibility
          isUserOwned
          isProviderOwned
          architecture
          fileSize
          minProvisionedSize
          createdAt
          deprecatedAt
          obsoletedAt
          status {
            state
            __typename
          }
          allowedUse {
            instance
            bareMetalServer
            __typename
          }
          userDataFormat
          operatingSystem {
            id
            osName: name
            version
            architecture
            description
            family
            vendor
            gpuSupport
            displayName
            dedicatedHostOnly
            __typename
          }
          zones
          __typename
        }
        __typename
      }
    }
    """

    payload = {
        "operationName": "provisionVSFetchImages",
        "query": query,
        "variables": {
            "pagination": {"limit": limit},
            "filter": {
                "regionID": region_id,
                "status": status,
                "ownerType": owner_type
            }
        }
    }

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Referer": "https://cloud.ibm.com/"
    }

    try:
        response = requests.post(
            IBM_GRAPHQL_URL,
            json=payload,
            headers=headers,
            timeout=30
        )

        if response.status_code != 200:
            print("❌ Request failed:", response.status_code)
            print(response.text)
            return []

        data = response.json()
        return (
            data.get("data", {})
                .get("images", {})
                .get("nodes", [])
        )

    except requests.exceptions.RequestException as e:
        print("❌ Network error:", e)
        return []

    except Exception as e:
        print("❌ Unexpected error:", e)
        return []


def filter_images(images, architecture=None, bm_only=False):
    """Filter images by architecture and/or bare metal compatibility."""
    result = images

    if architecture:
        result = [img for img in result if img.get("architecture") == architecture]

    if bm_only:
        result = [
            img for img in result
            if img.get("allowedUse", {}).get("bareMetalServer") is True
        ]

    return result


def display_images(images, label=""):
    if label:
        print(f"\n✅ {label}: {len(images)} image(s)\n")

    if not images:
        print("⚠️  No images found.")
        return

    print(f"{'#':<4} {'NAME':<52} {'ARCH':<8} {'OS FAMILY':<35} {'VERSION':<15} {'BM?':<5} {'STATE'}")
    print("-" * 130)

    for i, img in enumerate(images, 1):
        os_info = img.get("operatingSystem") or {}
        allowed = img.get("allowedUse") or {}
        status  = img.get("status") or {}

        print(
            f"{i:<4} "
            f"{img.get('name', 'N/A'):<52} "
            f"{img.get('architecture', 'N/A'):<8} "
            f"{os_info.get('family', 'N/A'):<35} "
            f"{str(os_info.get('version', 'N/A')):<15} "
            f"{'✔' if allowed.get('bareMetalServer') else '✘':<5} "
            f"{status.get('state', 'N/A')}"
        )


def pick_architecture(images):
    """Detect available architectures and ask user to pick one."""
    archs = sorted(set(img.get("architecture") for img in images if img.get("architecture")))

    print("\n🏗️  Available architectures:")
    for i, arch in enumerate(archs, 1):
        count = sum(1 for img in images if img.get("architecture") == arch)
        print(f"  {i}. {arch}  ({count} images)")

    while True:
        choice = input("\nSelect architecture number: ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(archs):
            return archs[int(choice) - 1]
        print(f"❌ Invalid choice. Enter a number between 1 and {len(archs)}.")


# -----------------------------
# Example usage
# -----------------------------
if __name__ == "__main__":

    print("\n🖼️  IBM Image Fetcher\n")

    region = input("Enter region (e.g., eu-de, us-south, eu-gb): ").strip()
    if not region:
        print("❌ Region cannot be empty")
        exit()

    owner = input("Owner type - provider / user [default: provider]: ").strip() or "provider"

    # Fetch all images
    all_images = fetch_images(region_id=region, owner_type=owner)
    if not all_images:
        print("⚠️  No images returned from API.")
        exit()

    display_images(all_images, label=f"All images in '{region}'")

    # Ask architecture
    selected_arch = pick_architecture(all_images)
    print(f"\n✔ Selected architecture: {selected_arch}")

    # Filter by arch
    arch_images = filter_images(all_images, architecture=selected_arch)
    display_images(arch_images, label=f"{selected_arch} images")

    # Filter bare metal only
    bm_images = filter_images(arch_images, bm_only=True)
    display_images(bm_images, label=f"Bare-metal-compatible {selected_arch} images")

    # Optional: pick one image for detail / cost fetch
    if bm_images:
        print("\n🔍 Enter image number to inspect (or press Enter to skip): ", end="")
        pick = input().strip()
        if pick.isdigit() and 1 <= int(pick) <= len(bm_images):
            chosen = bm_images[int(pick) - 1]
            print(f"\n✔ Selected image : {chosen.get('name')}")
            print(f"   Architecture  : {chosen.get('architecture')}")
            print(f"   OS Family     : {(chosen.get('operatingSystem') or {}).get('family')}")
            print(f"   Version       : {(chosen.get('operatingSystem') or {}).get('version')}")
            print(f"   Status        : {(chosen.get('status') or {}).get('state')}")