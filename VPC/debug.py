"""
DEBUG SCRIPT — dumps the EXACT raw JSON IBM returns to Python.
Run this FIRST to see what IBM actually sends back.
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

# ── EXACT payload that should return RHELSAPHANA_VCPU_HOURS ──────────────────
payload = {
    "operationName": "getVSICost",
    "query": """
query getVSICost($vsCostInput: CalculateVirtualServerCostInput!) {
  virtualServerResourceCost(input: $vsCostInput) {
    totalCost
    hourlyCost
    currency
    measures { measure quantity }
    metrics   { name subCost measureKey }
  }
}
""",
    "variables": {
        "vsCostInput": {
            "regionId":       "us-south",
            "planName":       "vsi",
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

print("📤 SENDING PAYLOAD:")
print(json.dumps(payload, indent=2))
print("\n" + "="*70 + "\n")

res  = requests.post(IBM_GRAPHQL_URL, json=payload, headers=headers, timeout=30)

print(f"📥 HTTP STATUS: {res.status_code}")
print(f"📥 RESPONSE HEADERS: {dict(res.headers)}\n")
print("📥 RAW RESPONSE BODY:")
print(res.text)
print("\n" + "="*70 + "\n")

# ── Also try with string quantities (IBM sometimes requires strings) ──────────
print("\n\n🔁 RETRY with STRING quantities (quantity as str, not int)...\n")

payload2 = {
    "operationName": "getVSICost",
    "query": """
query getVSICost($vsCostInput: CalculateVirtualServerCostInput!) {
  virtualServerResourceCost(input: $vsCostInput) {
    totalCost
    hourlyCost
    currency
    measures { measure quantity }
    metrics   { name subCost measureKey }
  }
}
""",
    "variables": {
        "vsCostInput": {
            "regionId":       "us-south",
            "planName":       "vsi",
            "country":        "USA",
            "currency":       "USD",
            "planPerProfile": False,
            "measures": [
                {"measure": "MEMORY",     "quantity": "1008"},   # string
                {"measure": "VCPU",       "quantity": "36"},     # string
                {"measure": "IMAGE",      "quantity": "is.image.rhelsaphana2"},
                {"measure": "IS_STORAGE", "quantity": "1080"},   # string
            ]
        }
    }
}

print("📤 SENDING PAYLOAD (string quantities):")
print(json.dumps(payload2, indent=2))
print()

res2 = requests.post(IBM_GRAPHQL_URL, json=payload2, headers=headers, timeout=30)
print(f"📥 HTTP STATUS: {res2.status_code}")
print("📥 RAW RESPONSE BODY:")
print(res2.text)