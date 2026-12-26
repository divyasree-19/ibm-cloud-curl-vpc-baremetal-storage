"""
test_profile.py  v2
===================
Fully dynamic IBM profile cost tester.
- No hardcoded prefix lists
- No hardcoded storage maps
- Derives everything from IBM API response fields
- Auto-probes billing mode if uncertain

USAGE: python test_profile.py
"""

import os, json, re, requests
from dotenv import load_dotenv
load_dotenv()

IBM_GRAPHQL_URL = "https://cloud.ibm.com/infrastructure/data/graphql"
IBM_IAM_URL     = "https://iam.cloud.ibm.com/identity/token"
HOURS           = 730

# ── Auth ──────────────────────────────────────────────────────────────────────
def get_token():
    res = requests.post(IBM_IAM_URL,
        data={"grant_type":"urn:ibm:params:oauth:grant-type:apikey",
              "apikey":os.getenv("IBM_CLOUD_API_KEY")},
        headers={"Content-Type":"application/x-www-form-urlencoded"})
    return res.json()["access_token"]

def hdrs(t):
    return {"Content-Type":"application/json","Authorization":f"Bearer {t}"}

# ── Fetch profile ─────────────────────────────────────────────────────────────
def fetch_profile(token, region, name):
    """Uses IBM UI's exact query — same fields IBM UI reads."""
    query = """
    query provisionVSFetchSizeData($filter: ManagedResourcesFilter) {
      flavors(filter: $filter) {
        nodes {
          id name memorySize numberOfVirtualCPUs family certifications
          generation vcpuManufacturer vcpuArchitecture
          localDisks { size quantity }
          gpuManufacturer gpuModel numberOfVirtualGPUs
          confidentialComputingModes { default values }
          workloads { className }
        }
      }
    }
    """
    res = requests.post(IBM_GRAPHQL_URL,
        json={"operationName":"provisionVSFetchSizeData","query":query,
              "variables":{"filter":{"regionID":region}}},
        headers=hdrs(token), timeout=30)
    nodes = res.json()["data"]["flavors"]["nodes"]
    return next((n for n in nodes if n["name"].lower()==name.lower()), None)

# ── GPU parse ─────────────────────────────────────────────────────────────────
GPU_CARDS = {"l4":"L4","l40s":"L40S","a100p":"A100P","a100":"A100",
             "h100":"H100","h200":"H200","gaudi3":"GAUDI3","v100":"V100"}

def parse_gpu(name):
    n = name.lower()
    if not n.startswith("gx"): return None
    segs = n.split("-",1)[1].split("x") if "-" in n else []
    if len(segs) < 3: return None
    m = re.match(r'(\d+)([a-z0-9]+)', segs[2])
    if not m: return None
    return (int(m.group(1)), GPU_CARDS.get(m.group(2), m.group(2).upper()))

# ── Image key ─────────────────────────────────────────────────────────────────
def image_key(os_input, is_ppp):
    paid = {"rhel":    ("Red Hat Enterprise Linux x86" if is_ppp else "is.image.rhel2"),
            "sles":    ("SUSE Linux Enterprise Server x86" if is_ppp else "is.image.sles2"),
            "windows": ("Windows Server" if is_ppp else "is.image.windows")}
    return paid.get(os_input, "is.image.other")

# ── GraphQL queries ───────────────────────────────────────────────────────────
VSI_Q = """query getVSICost($vsCostInput: CalculateVirtualServerCostInput!) {
  virtualServerResourceCost(input: $vsCostInput) {
    totalCost hourlyCost basePrice discountRatio currency
    measures { measure quantity }
    metrics   { name subCost measureKey }
  }
}"""

BOOT_Q = """query getVolumeCost($volumeCostInput: CalculateVolumeCostInput!) {
  blockVolumeResourceCost(input: $volumeCostInput) {
    totalCost hourlyCost currency
  }
}"""

# ── Call IBM cost API ─────────────────────────────────────────────────────────
def call_vsi(token, region, plan_name, is_ppp, measures):
    payload = {"query": VSI_Q, "variables":{"vsCostInput":{
        "regionId":region, "planName":plan_name,
        "country":"USA","currency":"USD",
        "planPerProfile":is_ppp, "measures":measures}}}
    res = requests.post(IBM_GRAPHQL_URL, json=payload, headers=hdrs(token), timeout=15)
    data = res.json()
    if "errors" in data:
        return None, data["errors"][0].get("message","error")
    return data["data"]["virtualServerResourceCost"], None

def call_boot(token, region, gb):
    payload = {"operationName":"getVolumeCost","query":BOOT_Q,
               "variables":{"volumeCostInput":{
                   "planName":"general-purpose","regionId":region,
                   "country":"USA","currency":"USD",
                   "measures":[{"measure":"VOLUME","quantity":gb}]}}}
    res = requests.post(IBM_GRAPHQL_URL, json=payload, headers=hdrs(token), timeout=15)
    return res.json()["data"]["blockVolumeResourceCost"]["hourlyCost"]

# ── DYNAMIC BILLING MODE PROBE ────────────────────────────────────────────────
def probe_billing_mode(token, region, profile, disk_sto, img, gpu_info):
    """
    Dynamically probe whether profile needs planPerProfile=True or False.
    Tries PPP first (most profiles), falls back to generic.
    Returns (result, plan_name, is_ppp, measures_used)
    """
    name   = profile["name"]
    vcpu   = profile["numberOfVirtualCPUs"]
    memory = profile["memorySize"]

    for is_ppp in [True, False]:
        plan_name = name if is_ppp else "vsi"
        measures  = [
            {"measure":"MEMORY","quantity":memory},
            {"measure":"VCPU",  "quantity":vcpu},
            {"measure":"IMAGE", "quantity":img},
        ]
        if disk_sto > 0:
            measures.append({"measure":"IS_STORAGE","quantity":disk_sto})
        if gpu_info:
            measures.append({"measure":"GPU",      "quantity":gpu_info[0]})
            measures.append({"measure":"GPU_CARD", "quantity":gpu_info[1]})
        if is_ppp:
            measures.append({"measure":"INSTANCE_MULTI_TENANT","quantity":1})

        result, err = call_vsi(token, region, plan_name, is_ppp, measures)
        if result:
            return result, plan_name, is_ppp, measures
        print(f"  ℹ️  planPerProfile={is_ppp} rejected: {err[:60]}")

    return None, None, None, None

# ── DYNAMIC CONFIDENTIAL COMPUTING PROBE ─────────────────────────────────────
def probe_confidential(token, region, profile, base_measures, is_ppp):
    """
    If profile has confidential computing modes, find the correct measure name.
    Returns (result, conf_measure_name) or (base_result, None)
    """
    conf = (profile.get("confidentialComputingModes") or {})
    conf_default = conf.get("default", "disabled")

    if not conf_default or conf_default == "disabled":
        return None, None

    mode = conf_default.upper()
    # Try most likely measure names
    candidates = [
        f"INSTANCE_MULTI_TENANT_{mode}",   # e.g. INSTANCE_MULTI_TENANT_SGX
        f"INSTANCE_MULTI_TENANT_TDX",
        mode,
    ]
    print(f"\n🔍 Confidential mode={mode} — probing measure name...")
    for cname in candidates:
        probe_measures = base_measures + [{"measure":cname,"quantity":1}]
        result, err = call_vsi(token, region,
            profile["name"] if is_ppp else "vsi", is_ppp, probe_measures)
        if result:
            metrics = result.get("metrics",[])
            if any(mode in m["name"].upper() for m in metrics):
                print(f"  ✅ '{cname}' confirmed → hourly=${result['hourlyCost']:.4f}")
                return result, cname
            else:
                print(f"  ⚠️  '{cname}' accepted but no {mode} metric returned")
        else:
            print(f"  ❌ '{cname}' rejected")
    return None, None

# ── MAIN ──────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("\n🔍 IBM Profile Cost Tester  v2\n")
    token = get_token()
    print("✅ IAM Token\n")

    pname    = input("Profile name (e.g. cx3dc-8x20, vx2d-2x28):  ").strip()
    region   = input("Region      (e.g. eu-de, us-south, in-mum): ").strip()
    os_input = input("OS          (centos/ubuntu/rhel/sles/windows): ").strip().lower()
    boot_gb  = int(input("Boot volume (GB) [default 100]:              ").strip() or "100")

    print(f"\n🔄 Fetching profile '{pname}'...")
    p = fetch_profile(token, region, pname)
    if not p:
        print(f"❌ Profile '{pname}' not found in '{region}'"); exit()

    # ── Extract all fields from IBM API response ──────────────────────────────
    name     = p["name"]
    vcpu     = p["numberOfVirtualCPUs"]
    memory   = p["memorySize"]
    family   = (p.get("family") or "").lower()
    disks    = p.get("localDisks") or []
    disk_sto = sum(d.get("size",0)*d.get("quantity",1) for d in disks)
    disk_str = " + ".join(f"{d['quantity']}×{d['size']}" for d in disks) or "none"
    certs    = p.get("certifications") or []
    gpu_info = parse_gpu(name)
    img      = image_key(os_input, True)  # start with PPP image key, adjust after probe

    print(f"\n{'='*60}")
    print(f"  📋 PROFILE  (from IBM API)")
    print(f"{'='*60}")
    print(f"  Name       : {name}")
    print(f"  Family     : {family}")
    print(f"  vCPU/RAM   : {vcpu} / {memory} GB")
    print(f"  Local disks: {disk_str}  → IS_STORAGE={disk_sto} GB")
    print(f"  Certs      : {certs or 'none'}")
    if gpu_info: print(f"  GPU        : {gpu_info[0]} × {gpu_info[1]}")
    conf_vals = (p.get("confidentialComputingModes") or {}).get("values",[])
    if conf_vals and conf_vals != ["disabled"]:
        print(f"  Confidential: {conf_vals}")

    # ── Step 1: Probe billing mode dynamically ────────────────────────────────
    print(f"\n🔄 Probing billing mode...")
    result, plan_name, is_ppp, measures = probe_billing_mode(
        token, region, p, disk_sto, img, gpu_info)

    if not result:
        print("❌ Both PPP and generic billing modes rejected by IBM")
        print("   This profile may not support cost queries in this region")
        exit()

    print(f"  ✅ Billing mode: {'PPP' if is_ppp else 'Generic'} "
          f"(planName='{plan_name}')")

    # Update image key now that we know is_ppp
    img = image_key(os_input, is_ppp)
    for m in measures:
        if m["measure"] == "IMAGE":
            m["quantity"] = img

    # ── Step 2: Probe confidential computing measure ──────────────────────────
    conf_result, conf_measure = probe_confidential(
        token, region, p, measures, is_ppp)
    if conf_result:
        result = conf_result
        measures = measures + [{"measure": conf_measure, "quantity": 1}]

    # ── Step 3: Final cost call with correct measures ─────────────────────────
    if conf_measure:
        # Already have result from confidential probe
        pass
    else:
        result, err = call_vsi(token, region, plan_name, is_ppp, measures)
        if not result:
            print(f"❌ Final cost call failed: {err}"); exit()

    # ── Step 4: Boot volume ───────────────────────────────────────────────────
    boot_hourly = call_boot(token, region, boot_gb)

    # ── Step 5: Parse costs ───────────────────────────────────────────────────
    metrics       = result.get("metrics",[])
    vsi_hourly    = result["hourlyCost"]
    vsi_total     = result["totalCost"]
    discount_ratio= result.get("discountRatio", 0)

    os_monthly  = 0
    sgx_monthly = 0
    for m in metrics:
        nu = m["name"].upper()
        if any(p in nu for p in ["REDHAT","SUSE_INSTANCE","SUSE_VCPU","WINDOWS","RHELSAP","SUSESAP"]):
            os_monthly = m["subCost"]
        if ("SGX" in nu or "TDX" in nu) and "INSTANCE_HOURS" in nu:
            sgx_monthly = m["subCost"]

    os_hourly  = os_monthly / HOURS
    sgx_hourly = sgx_monthly / HOURS
    compute_hr = vsi_hourly - os_hourly - sgx_hourly
    final_mo   = vsi_total + boot_hourly * HOURS
    final_hr   = vsi_hourly + boot_hourly

    # ── Print payload ─────────────────────────────────────────────────────────
    print(f"\n{'='*60}")
    print(f"  📤 FINAL PAYLOAD")
    print(f"{'='*60}")
    print(json.dumps({
        "regionId":region,"planName":plan_name,
        "planPerProfile":is_ppp,"measures":measures}, indent=2))

    # ── Print raw metrics ─────────────────────────────────────────────────────
    print(f"\n{'='*60}")
    print(f"  📊 IBM METRICS")
    print(f"{'='*60}")
    for m in metrics:
        print(f"  {m['name']:<42} ${m['subCost']:>10.4f}/mo")

    # ── Print summary ─────────────────────────────────────────────────────────
    print(f"\n{'='*60}")
    print(f"  💰 COST SUMMARY")
    print(f"{'='*60}")
    print(f"  Virtual server instance    ${compute_hr:>9.4f}/hr")
    print(f"    {vcpu} vCPUs | {memory} GB RAM"
          + (f" | {disk_sto} GB storage" if disk_sto else ""))
    if sgx_monthly:
        print(f"  Feature add: SGX/TDX       ${sgx_hourly:>9.4f}/hr  (${sgx_monthly:.2f}/mo)")
    if os_monthly:
        print(f"  OS licence                 ${os_hourly:>9.4f}/hr  (${os_monthly:.2f}/mo)")
    else:
        print(f"  OS licence                 $      0.0000/hr  (free tier)")
    print(f"  Boot volume ({boot_gb} GB)       ${boot_hourly:>9.4f}/hr")
    print(f"  {'─'*45}")
    if discount_ratio:
        print(f"  Sustained usage discount   {discount_ratio}%")
    print(f"  {'─'*45}")
    print(f"  Total estimated cost       ${final_mo:>12,.2f}/mo")
    print(f"  Total hourly               ${final_hr:>9.4f}/hr")
    print(f"{'='*60}")

    print(f"\n📋 MEASURES ECHO")
    for m in result.get("measures",[]):
        print(f"  {m['measure']:<32} {m['quantity']}")