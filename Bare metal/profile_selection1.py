'''
   profile fetching 
'''

import requests
import json

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"


def fetch_bare_metal_profiles(region_id):
    query = """
    query provisionVSFetchSizeData($filter: ManagedResourcesFilter) {
      bareMetalProfiles(filter: $filter) {
        nodes {
          id
          name
          memorySize
          numberOfVirtualCPUs
          numberOfCores
          numberOfSockets
          numaCount
          bandwidth
          networkBandwidthMode
          certifications
          clusterNetworkAttachmentCount
          supportedClusterNetworkProfiles {
            name
            nicPerSubnet
            __typename
          }
          bandwidthValues
          bandwidthDefault
          bandwidthPerNic
          totalVolumeBandwidth
          tpmDefaultMode
          tpmSupportedModes
          consoleTypes
          vniSupported
          family
          generation
          defaultVolumeBandwidthQosMode
          volumeBandwidthQosModes
          vcpuArchitecture
          vcpuManufacturer
          userInterfaceCategories
          numberOfVirtualGPUs
          maxVNICCount
          memorySizeGPU
          gpuManufacturer
          gpuModel
          localDisks {
            size
            quantity
            __typename
          }
          availabilityClass {
            default
            values
            __typename
          }
          secureBootModes {
            default
            values
            __typename
          }
          confidentialComputingModes {
            default
            values
            __typename
          }
          vcpuPercentage {
            default
            values
            __typename
          }
          availableZones {
            name
            __typename
          }
          availabilityRegions {
            name
            zones {
              universalName
              __typename
            }
            __typename
          }
          workloads {
            className
            subclasses {
              subclassName
              __typename
            }
            __typename
          }
          reservationTerms
          __typename
        }
        __typename
      }
    }
    """

    payload = {
        "operationName": "provisionVSFetchSizeData",
        "query": query,
        "variables": {
            "filter": {
                "regionID": region_id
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
                .get("bareMetalProfiles", {})
                .get("nodes", [])
        )

    except requests.exceptions.RequestException as e:
        print("❌ Network error:", e)
        return []

    except Exception as e:
        print("❌ Unexpected error:", e)
        return []


def display_profiles(profiles, region_id):
    print(f"\n✅ Total bare metal profiles in '{region_id}': {len(profiles)}\n")

    if not profiles:
        print("⚠️  No profiles found or API returned empty data.")
        return

    print(f"{'ID':<30} {'vCPU':>6} {'Cores':>6} {'Sockets':>8} {'RAM (GB)':>10} {'BW (Mbps)':>10} {'Family':<12} {'Gen'}")
    print("-" * 100)

    for p in profiles:
        print(
            f"{p.get('id', 'N/A'):<30} "
            f"{p.get('numberOfVirtualCPUs', 'N/A'):>6} "
            f"{p.get('numberOfCores', 'N/A'):>6} "
            f"{p.get('numberOfSockets', 'N/A'):>8} "
            f"{p.get('memorySize', 'N/A'):>10} "
            f"{p.get('bandwidth', 'N/A'):>10} "
            f"{p.get('family', 'N/A'):<12} "
            f"{p.get('generation', 'N/A')}"
        )


def display_profile_detail(profile):
    """Pretty print full details of a single profile."""
    print(f"\n{'='*60}")
    print(f"  Profile: {profile.get('id')}")
    print(f"{'='*60}")
    print(f"  vCPUs        : {profile.get('numberOfVirtualCPUs')}")
    print(f"  Cores        : {profile.get('numberOfCores')}")
    print(f"  Sockets      : {profile.get('numberOfSockets')}")
    print(f"  NUMA Count   : {profile.get('numaCount')}")
    print(f"  Memory (GB)  : {profile.get('memorySize')}")
    print(f"  Bandwidth    : {profile.get('bandwidth')} Mbps")
    print(f"  BW Mode      : {profile.get('networkBandwidthMode')}")
    print(f"  Family       : {profile.get('family')}")
    print(f"  Generation   : {profile.get('generation')}")
    print(f"  vCPU Arch    : {profile.get('vcpuArchitecture')}")
    print(f"  vCPU Mfr     : {profile.get('vcpuManufacturer')}")
    print(f"  VNI Supported: {profile.get('vniSupported')}")
    print(f"  Max VNICs    : {profile.get('maxVNICCount')}")

    zones = [z.get("name") for z in profile.get("availableZones", [])]
    print(f"  Zones        : {', '.join(zones) if zones else 'N/A'}")

    disks = profile.get("localDisks", [])
    if disks:
        print(f"  Local Disks  :")
        for d in disks:
            print(f"    - {d.get('quantity')}x {d.get('size')} GB")

    workloads = profile.get("workloads", [])
    if workloads:
        print(f"  Workloads    :")
        for w in workloads:
            subs = [s.get("subclassName") for s in w.get("subclasses", [])]
            print(f"    - {w.get('className')}: {', '.join(subs)}")

    certs = profile.get("certifications", [])
    if certs:
        print(f"  Certifications: {', '.join(certs)}")

    print(f"  Reservation  : {profile.get('reservationTerms')}")


# -----------------------------
# Example usage
# -----------------------------
if __name__ == "__main__":

    print("\n🖥️  IBM Bare Metal Profile Fetcher\n")

    region = input("Enter region (e.g., eu-de, us-south, eu-gb): ").strip()
    if not region:
        print("❌ Region cannot be empty")
        exit()

    profiles = fetch_bare_metal_profiles(region)
    display_profiles(profiles, region)

    # Optional: show full detail for one profile
    if profiles:
        print("\n🔍 Show full detail for a specific profile?")
        profile_id = input("Enter profile ID (or press Enter to skip): ").strip()
        if profile_id:
            match = next((p for p in profiles if p.get("id") == profile_id), None)
            if match:
                display_profile_detail(match)
            else:
                print(f"❌ Profile '{profile_id}' not found in results.")