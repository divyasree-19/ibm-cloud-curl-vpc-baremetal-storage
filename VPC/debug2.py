"""
TEST: Use planPerProfile=True with planName=ux2d-36x1008
The browser uses this mode even for ux2d profiles.
IBM overrides IMAGE quantity in generic vsi mode — profile-based mode is needed.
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

# ── TEST A: planPerProfile=True, planName=ux2d-36x1008, IMAGE=billing string ──
print("=" * 70)
print("TEST A: planPerProfile=True, planName='ux2d-36x1008', IMAGE=billing string")
print("=" * 70)
payload_a = {
    "operationName": "getVSICost",
    "query": VSI_COST_QUERY,
    "variables": {
        "vsCostInput": {
            "regionId":       "us-south",
            "planName":       "ux2d-36x1008",
            "country":        "USA",
            "currency":       "USD",
            "planPerProfile": True,
            "measures": [
                {"measure": "MEMORY",               "quantity": 1008},
                {"measure": "VCPU",                 "quantity": 36},
                {"measure": "IMAGE",                "quantity": "is.image.rhelsaphana2"},
                {"measure": "IS_STORAGE",           "quantity": 1080},
                {"measure": "INSTANCE_MULTI_TENANT","quantity": 1},
            ]
        }
    }
}
res_a = requests.post(IBM_GRAPHQL_URL, json=payload_a, headers=headers, timeout=30)
print("RAW RESPONSE:")
print(res_a.text)
print()

# ── TEST B: planPerProfile=True, planName=ux2d-36x1008, IMAGE=actual image ID ──
print("=" * 70)
print("TEST B: planPerProfile=True, planName='ux2d-36x1008', IMAGE=actual image ID")
print("=" * 70)
# Use the image ID from your earlier run
payload_b = {
    "operationName": "getVSICost",
    "query": VSI_COST_QUERY,
    "variables": {
        "vsCostInput": {
            "regionId":       "us-south",
            "planName":       "ux2d-36x1008",
            "country":        "USA",
            "currency":       "USD",
            "planPerProfile": True,
            "measures": [
                {"measure": "MEMORY",               "quantity": 1008},
                {"measure": "VCPU",                 "quantity": 36},
                {"measure": "IMAGE",                "quantity": "us-south~r006-88c6ddce-932c-4010-8d46-35dec8609b1d"},
                {"measure": "IS_STORAGE",           "quantity": 1080},
                {"measure": "INSTANCE_MULTI_TENANT","quantity": 1},
            ]
        }
    }
}
res_b = requests.post(IBM_GRAPHQL_URL, json=payload_b, headers=headers, timeout=30)
print("RAW RESPONSE:")
print(res_b.text)
print()

# ── TEST C: planPerProfile=False, planName=ux2d-36x1008 (profile name, not vsi) ──
print("=" * 70)
print("TEST C: planPerProfile=False, planName='ux2d-36x1008' (not 'vsi')")
print("=" * 70)
payload_c = {
    "operationName": "getVSICost",
    "query": VSI_COST_QUERY,
    "variables": {
        "vsCostInput": {
            "regionId":       "us-south",
            "planName":       "ux2d-36x1008",
            "country":        "USA",
            "currency":       "USD",
            "planPerProfile": False,
            "measures": [
                {"measure": "MEMORY",     "quantity": 1008},
                {"measure": "VCPU",       "quantity": 36},
                {"measure": "IMAGE",      "quantity": "is.image.rhelsaphana2"},
                {"measure": "IS_STORAGE", "quantity": 1080},
            ]
        }
    }
}
res_c = requests.post(IBM_GRAPHQL_URL, json=payload_c, headers=headers, timeout=30)
print("RAW RESPONSE:")
print(res_c.text)