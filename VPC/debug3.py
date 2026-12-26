"""
STRATEGY: IBM blocks SAP OS billing for ux2d via API (needs plan_id from browser session).
WORKAROUND: Fetch SAP RHEL OS licence cost using a SMALL standard profile (bx2-2x8)
            which IBM DOES allow, then SCALE it by actual vCPU count.

SAP RHEL is billed per-vCPU. So:
  cost_for_bx2_2x8 (2 vCPUs) → divide by 2 → per-vCPU rate → multiply by actual vCPUs
"""
import requests
import json
import os
from dotenv import load_dotenv

load_dotenv()

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"
IBM_IAM_URL     = "https://iam.cloud.ibm.com/identity/token"

def get_iam_token():
    api_key = os.getenv("IBM_CLOUD_API_KEY")
    res = requests.post(
        IBM_IAM_URL,
        data={"grant_type": "urn:ibm:params:oauth:grant-type:apikey", "apikey": api_key},
        headers={"Content-Type": "application/x-www-form-urlencoded"}
    )
    return res.json()["access_token"]

token = get_iam_token()
print("✅ Token OK\n")

headers = {
    "Content-Type": "application/json",
    "Authorization": f"Bearer {token}"
}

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

# ── TEST: Use planName='vsi', planPerProfile=False, with small vCPU count ──
# Try different small vCPU values to get SAP RHEL rate per vCPU

for vcpus in [2, 4, 8]:
    print("=" * 70)
    print(f"TEST: planName='vsi', planPerProfile=False, VCPU={vcpus}, IMAGE=is.image.rhelsaphana2")
    print("=" * 70)
    payload = {
        "operationName": "getVSICost",
        "query": VSI_COST_QUERY,
        "variables": {
            "vsCostInput": {
                "regionId":       "us-south",
                "planName":       "vsi",
                "country":        "USA",
                "currency":       "USD",
                "planPerProfile": False,
                "measures": [
                    {"measure": "MEMORY",     "quantity": 8},
                    {"measure": "VCPU",       "quantity": vcpus},
                    {"measure": "IMAGE",      "quantity": "is.image.rhelsaphana2"},
                    {"measure": "IS_STORAGE", "quantity": 100},
                ]
            }
        }
    }
    res = requests.post(IBM_GRAPHQL_URL, json=payload, headers=headers, timeout=30)
    data = res.json()
    
    if "errors" in data:
        print(f"❌ ERROR: {data['errors'][0]['message']}")
    else:
        result = data["data"]["virtualServerResourceCost"]
        metrics = result.get("metrics", [])
        measures = result.get("measures", [])
        
        # Check what IBM returned for IMAGE measure
        for m in measures:
            if m["measure"] == "IMAGE":
                print(f"  IBM IMAGE quantity returned: {m['quantity']}")
        
        print(f"  Metrics returned:")
        for m in metrics:
            print(f"    {m['name']:<42} subCost={m['subCost']:.4f}")
        
        # Check if SAP metric present
        sap_metrics = [m for m in metrics if "RHELSAPHANA" in m["name"].upper()]
        if sap_metrics:
            sap_cost = sap_metrics[0]["subCost"]
            per_vcpu = sap_cost / vcpus
            scaled_36 = per_vcpu * 36
            print(f"\n  ✅ RHELSAPHANA found! subCost={sap_cost:.4f}/mo for {vcpus} vCPUs")
            print(f"     Per vCPU rate : ${per_vcpu:.4f}/mo")
            print(f"     Scaled to 36  : ${scaled_36:.4f}/mo = ${scaled_36/730:.4f}/hr")
        else:
            print(f"\n  ❌ No RHELSAPHANA metric — IBM overrides IMAGE to 'is.image.other'")
    print()

# ── Also test: what does IBM return for non-SAP RHEL? ──
print("=" * 70)
print("TEST: non-SAP RHEL — IMAGE='Red Hat Enterprise Linux-new', VCPU=2")
print("=" * 70)
payload_rhel = {
    "operationName": "getVSICost",
    "query": VSI_COST_QUERY,
    "variables": {
        "vsCostInput": {
            "regionId":       "us-south",
            "planName":       "vsi",
            "country":        "USA",
            "currency":       "USD",
            "planPerProfile": False,
            "measures": [
                {"measure": "MEMORY",     "quantity": 8},
                {"measure": "VCPU",       "quantity": 2},
                {"measure": "IMAGE",      "quantity": "Red Hat Enterprise Linux-new"},
                {"measure": "IS_STORAGE", "quantity": 100},
            ]
        }
    }
}
res_rhel = requests.post(IBM_GRAPHQL_URL, json=payload_rhel, headers=headers, timeout=30)
data_rhel = res_rhel.json()
if "errors" in data_rhel:
    print(f"❌ ERROR: {data_rhel['errors'][0]['message']}")
else:
    result = data_rhel["data"]["virtualServerResourceCost"]
    for m in result.get("metrics", []):
        print(f"  {m['name']:<42} subCost={m['subCost']:.4f}")
    for m in result.get("measures", []):
        if m["measure"] == "IMAGE":
            print(f"  IBM IMAGE returned: {m['quantity']}")