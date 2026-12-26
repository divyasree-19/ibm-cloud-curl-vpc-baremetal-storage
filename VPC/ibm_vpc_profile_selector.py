#!/usr/bin/env python3
"""
IBM Cloud VPC/Bare Metal Profile Selection Engine
Selects best matching compute profile using UI constraints + ceiling logic
"""

import requests
import json
from typing import Optional, List, Dict, Union

# ============================================================================
# CONFIGURATION - IBM GraphQL Endpoint
# ============================================================================
GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"

# Available discrete UI values (CEILING SELECTION POOLS)
# Update these based on actual API response if needed
AVAILABLE_VCPU_VALUES = [2, 4, 8, 16, 24, 32, 48, 64, 96, 128, 176, 192]
AVAILABLE_RAM_VALUES = [4, 5, 8, 10, 16, 20, 32, 40, 48, 64, 80, 96, 120, 128, 160, 192, 240, 256, 320, 384, 440, 480, 512, 640, 880, 1792]

# ============================================================================
# GRAPHQL QUERY - CORRECT IBM SCHEMA
# ============================================================================
PROVISION_QUERY = """
query provisionVSFetchSizeData($filter: ManagedResourcesFilter) {
  flavors(filter: $filter) {
    nodes {
      id
      name
      memorySize
      numberOfVirtualCPUs
      numberOfCores
      family
      generation
      bandwidth
      vcpuArchitecture
      vcpuManufacturer
      availableZones { name }
      localDisks { size quantity }
      reservationTerms
      certifications
      workloads { className subclasses { subclassName } }
    }
  }
}
"""

# ============================================================================
# HELPER FUNCTIONS
# ============================================================================

def ceiling_select(value: Union[int, float], available: List[int]) -> int:
    """Select smallest available value >= requested value"""
    for avail in sorted(available):
        if avail >= value:
            return avail
    return available[-1]  # Fallback to max if nothing fits

def resolve_range(user_input: Union[int, str], available: List[int]) -> tuple:
    """Resolve single value or range to (min, max) using ceiling logic"""
    if isinstance(user_input, (int, float)):
        val = ceiling_select(user_input, available)
        return val, val
    elif isinstance(user_input, str) and '-' in user_input:
        parts = user_input.split('-')
        min_val = ceiling_select(int(parts[0].strip()), available)
        max_val = ceiling_select(int(parts[1].strip()), available)
        return min_val, max_val
    else:
        val = ceiling_select(int(user_input), available)
        return val, val

def fetch_profiles(region: str, sap_filter: bool = False) -> Optional[List[Dict]]:
    """Fetch available profiles from IBM GraphQL API"""
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0"
    }
    
    variables = {"filter": {"regionID": region}}
    
    params = {
        "bss_account": "",  # Will be populated by IBM session
        "account_context": "",
        "country": "USA"  # Critical: Use USA not IND for internal APIs
    }
    
    payload = {
        "operationName": "provisionVSFetchSizeData",
        "variables": variables,
        "query": PROVISION_QUERY
    }
    
    try:
        response = requests.post(
            GRAPHQL_URL, 
            params=params, 
            headers=headers, 
            json=payload,
            timeout=30
        )
        response.raise_for_status()
        data = response.json()
        
        if "data" in data and "flavors" in data["data"]:
            profiles = data["data"]["flavors"]["nodes"]
            # Apply SAP filter if needed
            if sap_filter:
                profiles = [p for p in profiles if any(
                    w.get("className") == "sap" for w in p.get("workloads", [])
                )]
            return profiles
        return None
    except Exception as e:
        print(f"⚠️ API fetch error: {e}")
        return None

def filter_profiles(profiles: List[Dict], 
                   min_vcpu: int, max_vcpu: int,
                   min_ram: int, max_ram: int,
                   os_filter: Optional[str] = None) -> List[Dict]:
    """Filter profiles by resolved constraints"""
    matches = []
    for p in profiles:
        vcpu = p.get("numberOfVirtualCPUs", 0)
        ram = p.get("memorySize", 0)
        
        if not (min_vcpu <= vcpu <= max_vcpu):
            continue
        if not (min_ram <= ram <= max_ram):
            continue
        # OS filter is typically handled server-side, skip client-side for now
        matches.append(p)
    return matches

def select_best_profile(matches: List[Dict], target_vcpu: int, target_ram: int) -> Dict:
    """Select best match: prefer smallest profile that satisfies requirements"""
    if not matches:
        return None
    
    # Score by: (vcpu_diff + ram_diff) - prefer minimal over-provisioning
    def score(p):
        vcpu_diff = p["numberOfVirtualCPUs"] - target_vcpu
        ram_diff = p["memorySize"] - target_ram
        return vcpu_diff + ram_diff
    
    return min(matches, key=score)

# ============================================================================
# MAIN SELECTION ENGINE
# ============================================================================

def select_profile(region: str, vcpu_input: Union[int, str], 
                   ram_input: Union[int, str], 
                   os: Optional[str] = None,
                   sap: bool = False) -> Dict:
    """
    Main entry point: Select best IBM Cloud profile
    
    Args:
        region: IBM region ID (e.g., "us-east", "eu-de")
        vcpu_input: vCPU count or range (e.g., 24 or "16-32")
        ram_input: RAM in GB or range (e.g., 96 or "64-128")
        os: Optional OS hint ("linux", "windows")
        sap: Whether SAP workload is required
    
    Returns:
        Dict with selected profile details and reasoning
    """
    
    # Step 1: Resolve target values using ceiling selection
    min_vcpu, max_vcpu = resolve_range(vcpu_input, AVAILABLE_VCPU_VALUES)
    min_ram, max_ram = resolve_range(ram_input, AVAILABLE_RAM_VALUES)
    
    current_min_vcpu, current_max_vcpu = min_vcpu, max_vcpu
    current_min_ram, current_max_ram = min_ram, max_ram
    
    # Step 2: Initial fetch
    profiles = fetch_profiles(region, sap_filter=sap)
    if not profiles:
        return {"error": "Failed to fetch profiles from IBM API"}
    
    # Step 3: Initial filter
    matches = filter_profiles(profiles, current_min_vcpu, current_max_vcpu,
                             current_min_ram, current_max_ram, os)
    
    # Step 4: Fallback expansion if no matches
    if not matches:
        # Expand RAM first (priority 1)
        for ram_val in sorted(AVAILABLE_RAM_VALUES):
            if ram_val > current_max_ram:
                current_max_ram = ram_val
                matches = filter_profiles(profiles, current_min_vcpu, current_max_vcpu,
                                         current_min_ram, current_max_ram, os)
                if matches:
                    break
        
        # Expand vCPU if still no matches (priority 2)
        if not matches:
            for vcpu_val in sorted(AVAILABLE_VCPU_VALUES):
                if vcpu_val > current_max_vcpu:
                    current_max_vcpu = vcpu_val
                    matches = filter_profiles(profiles, current_min_vcpu, current_max_vcpu,
                                             current_min_ram, current_max_ram, os)
                    if matches:
                        break
    
    # Step 5: Return result
    if matches:
        target_vcpu = vcpu_input if isinstance(vcpu_input, (int, float)) else int(str(vcpu_input).split('-')[0])
        target_ram = ram_input if isinstance(ram_input, (int, float)) else int(str(ram_input).split('-')[0])
        
        best = select_best_profile(matches, target_vcpu, target_ram)
        
        return {
            "selected_profile": {
                "id": best["id"],
                "name": best["name"],
                "vCPU": best["numberOfVirtualCPUs"],
                "RAM_GB": best["memorySize"],
                "family": best["family"],
                "architecture": best["vcpuArchitecture"],
                "region": region,
                "os": os,
                "sap_enabled": sap
            },
            "matched_profile_id": best["id"],
            "reason": f"Selected {best['name']}: {best['numberOfVirtualCPUs']} vCPU, {best['memorySize']}GB RAM "
                     f"(family: {best['family']}) - smallest profile meeting your requirements "
                     f"with ceiling selection from available UI values"
        }
    else:
        return {
            "error": "No matching profile found even after expansion",
            "attempted": {
                "vCPU_range": [current_min_vcpu, current_max_vcpu],
                "RAM_range": [current_min_ram, current_max_ram],
                "region": region,
                "sap": sap
            }
        }

# ============================================================================
# USER INTERACTION LAYER
# ============================================================================

def get_user_input():
    """Collect inputs from user via CLI"""
    print("\n" + "="*60)
    print("🔷 IBM Cloud Profile Selector")
    print("="*60 + "\n")
    
    region = input("📍 Enter region (e.g., us-east, eu-de, jp-tok): ").strip().lower()
    
    os_type = input("🖥️  Enter OS (linux/windows, or press Enter to skip): ").strip().lower()
    if not os_type:
        os_type = None
    
    vcpu_input = input("⚡ Enter vCPU (number or range like 16-32): ").strip()
    try:
        if '-' in vcpu_input:
            parts = vcpu_input.split('-')
            vcpu_input = (int(parts[0]), int(parts[1]))
        else:
            vcpu_input = int(vcpu_input)
    except ValueError:
        print("⚠️ Invalid vCPU format, defaulting to 8")
        vcpu_input = 8
    
    ram_input = input("🧠 Enter RAM in GB (number or range like 64-128): ").strip()
    try:
        if '-' in ram_input:
            parts = ram_input.split('-')
            ram_input = (int(parts[0]), int(parts[1]))
        else:
            ram_input = int(ram_input)
    except ValueError:
        print("⚠️ Invalid RAM format, defaulting to 32")
        ram_input = 32
    
    sap_input = input("🔷 SAP workload? (y/N): ").strip().lower()
    sap = sap_input in ['y', 'yes', 'true']
    
    return {
        "region": region,
        "vcpu": vcpu_input,
        "ram": ram_input,
        "os": os_type if os_type else None,
        "sap": sap
    }

def main():
    """Main CLI entry point"""
    inputs = get_user_input()
    
    print(f"\n🔍 Searching for profile with:")
    print(f"   Region: {inputs['region']}")
    print(f"   vCPU: {inputs['vcpu']}")
    print(f"   RAM: {inputs['ram']} GB")
    if inputs['os']:
        print(f"   OS: {inputs['os']}")
    if inputs['sap']:
        print(f"   ✅ SAP Certified")
    
    print("\n⏳ Querying IBM Cloud...")
    
    result = select_profile(
        region=inputs["region"],
        vcpu_input=inputs["vcpu"],
        ram_input=inputs["ram"],
        os=inputs["os"],
        sap=inputs["sap"]
    )
    
    print("\n" + "="*60)
    if "error" in result:
        print(f"❌ {result['error']}")
        if "attempted" in result:
            print(f"   Attempted: vCPU {result['attempted']['vCPU_range']}, "
                  f"RAM {result['attempted']['RAM_range']} GB")
    else:
        print("✅ Profile Selected!")
        print(f"\n📋 Details:")
        for key, value in result["selected_profile"].items():
            print(f"   {key}: {value}")
        print(f"\n💡 Reason: {result['reason']}")
    print("="*60 + "\n")

if __name__ == "__main__":
    main()