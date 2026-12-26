import { useState } from "react";

const PLANS = ["general-purpose", "5iops-tier", "10iops-tier", "custom"];

const SERVICES = {
  vpc: {
    label: "VPC virtual server",
    endpoint: "/api/vpc",
    defaults: {
      region: "us-south", vcpu: "4", ram: "16", boot_storage: 100,
      os: "ubuntu", arch: "amd64", sap_profile: false, sap_image: false,
      attached_plan: "", attached_gb: "",
    },
  },
  baremetal: {
    label: "Bare metal",
    endpoint: "/api/baremetal",
    defaults: {
      region: "us-south", vcpu: "48", ram: "256", os: "rhel", arch: "amd64",
      sap_profile: false, sap_os: false, storage_plan: "", storage_volume: "",
    },
  },
  storage: {
    label: "Block storage",
    endpoint: "/api/storage",
    defaults: { region: "us-south", plan: "general-purpose", volume: 100 },
  },
};

function money(v, currency = "USD", digits = 2) {
  if (v === null || v === undefined) return "—";
  return `${currency === "USD" ? "$" : ""}${Number(v).toLocaleString(undefined, {
    minimumFractionDigits: digits, maximumFractionDigits: digits,
  })}${currency && currency !== "USD" ? " " + currency : ""}`;
}

/* ---------- small form pieces ---------- */
function Field({ label, hint, children }) {
  return (
    <label className="field">
      <span className="label">{label}</span>
      {children}
      {hint && <span className="hint">{hint}</span>}
    </label>
  );
}

function Text({ form, set, name, ...rest }) {
  return <input value={form[name]} onChange={(e) => set(name, e.target.value)} {...rest} />;
}

function Select({ form, set, name, options, blank }) {
  return (
    <select value={form[name]} onChange={(e) => set(name, e.target.value)}>
      {blank && <option value="">{blank}</option>}
      {options.map((o) => <option key={o} value={o}>{o}</option>)}
    </select>
  );
}

function Check({ form, set, name, label }) {
  return (
    <label className="check">
      <input type="checkbox" checked={form[name]} onChange={(e) => set(name, e.target.checked)} />
      {label}
    </label>
  );
}

/* ---------- per-service forms ---------- */
function VpcForm(p) {
  return (
    <>
      <div className="grid">
        <Field label="Region"><Text {...p} name="region" required /></Field>
        <Field label="vCPU" hint="e.g. 24 or 64-96"><Text {...p} name="vcpu" required /></Field>
        <Field label="RAM (GB)" hint="e.g. 96 or 384-1536"><Text {...p} name="ram" required /></Field>
        <Field label="Boot volume (GB)"><Text {...p} name="boot_storage" type="number" min="10" max="250" /></Field>
        <Field label="OS" hint="rhel, ubuntu, sles, windows, sap, hana…"><Text {...p} name="os" /></Field>
        <Field label="Architecture"><Select {...p} name="arch" options={["amd64", "s390x"]} /></Field>
        <Field label="Attached volume plan"><Select {...p} name="attached_plan" options={PLANS} blank="None" /></Field>
        <Field label="Attached volume (GB)">
          <Text {...p} name="attached_gb" type="number" min="1" disabled={!p.form.attached_plan} />
        </Field>
      </div>
      <div className="checks">
        <Check {...p} name="sap_profile" label="SAP profile" />
        <Check {...p} name="sap_image" label="SAP image" />
      </div>
    </>
  );
}

function BareMetalForm(p) {
  return (
    <>
      <div className="grid">
        <Field label="Region"><Text {...p} name="region" required /></Field>
        <Field label="vCPU" hint="e.g. 48 or 16-24"><Text {...p} name="vcpu" required /></Field>
        <Field label="RAM (GB)" hint="e.g. 256 or 128-256"><Text {...p} name="ram" required /></Field>
        <Field label="OS" hint="rhel, ubuntu, windows, sles"><Text {...p} name="os" /></Field>
        <Field label="Architecture"><Select {...p} name="arch" options={["amd64", "s390x"]} /></Field>
        <Field label="Block storage plan"><Select {...p} name="storage_plan" options={PLANS} blank="None" /></Field>
        <Field label="Storage volume (GB)">
          <Text {...p} name="storage_volume" type="number" min="1" disabled={!p.form.storage_plan} />
        </Field>
      </div>
      <div className="checks">
        <Check {...p} name="sap_profile" label="SAP profile" />
        <Check {...p} name="sap_os" label="SAP OS image" />
      </div>
    </>
  );
}

function StorageForm(p) {
  return (
    <div className="grid">
      <Field label="Region"><Text {...p} name="region" required /></Field>
      <Field label="Plan"><Select {...p} name="plan" options={PLANS} /></Field>
      <Field label="Volume (GB)"><Text {...p} name="volume" type="number" min="1" required /></Field>
    </div>
  );
}

const FORMS = { vpc: VpcForm, baremetal: BareMetalForm, storage: StorageForm };

/* ---------- result ---------- */
function Summary({ service, s }) {
  const c = s.currency || "USD";
  const rows =
    service === "vpc" ? [
      ["Profile", s.profile], ["Image", s.image],
      ["Subtotal", money(s.subtotal, c) + " /mo"], ["Sustained usage discount", money(s.discount, c)],
      ["Hourly", money(s.hourly, c, 3) + " /hr"],
    ] : service === "baremetal" ? [
      ["Profile", s.profile], ["Server monthly", money(s.monthly, c) + " /mo"],
      ["Storage monthly", s.storage_monthly != null ? money(s.storage_monthly, c) + " /mo" : "not included"],
      ["Hourly", money(s.hourly, c, 4) + " /hr"],
    ] : [
      ["Hourly", s.hourly != null ? `$${s.hourly} /hr` : "—"],
    ];
  const total = service === "baremetal" ? (s.grand_total ?? s.monthly) : s.monthly;
  return (
    <div className="summary">
      <div className="total">
        <span className="label">Total estimated cost</span>
        <span className="amount">{money(total, c)}<small> /mo</small></span>
      </div>
      <dl>
        {rows.filter(([, v]) => v).map(([k, v]) => (
          <div key={k}><dt>{k}</dt><dd>{v}</dd></div>
        ))}
      </dl>
    </div>
  );
}

const OPTIONAL = ["attached_plan", "attached_gb", "storage_plan", "storage_volume"];
const NUMERIC = ["boot_storage", "attached_gb", "storage_volume", "volume"];

function toPayload(form) {
  const out = {};
  for (const [k, v] of Object.entries(form)) {
    if (v === "" && OPTIONAL.includes(k)) out[k] = null;
    else if (NUMERIC.includes(k)) out[k] = Number(v);
    else out[k] = typeof v === "string" ? v.trim() : v;
  }
  // a volume size without a plan means nothing to the scripts
  if (out.attached_plan === null) out.attached_gb = null;
  if (out.storage_plan === null) out.storage_volume = null;
  return out;
}

function errorText(body) {
  if (Array.isArray(body?.detail)) {
    return body.detail.map((d) => `${d.loc?.slice(-1)[0]}: ${d.msg}`).join("; ");
  }
  return body?.error || body?.detail || "Request failed";
}

export default function App() {
  const [service, setService] = useState("vpc");
  const [forms, setForms] = useState(() =>
    Object.fromEntries(Object.entries(SERVICES).map(([k, v]) => [k, { ...v.defaults }]))
  );
  const [results, setResults] = useState({});
  const [loading, setLoading] = useState(false);

  const form = forms[service];
  const set = (name, value) =>
    setForms((f) => ({ ...f, [service]: { ...f[service], [name]: value } }));
  const result = results[service];
  const FormBody = FORMS[service];

  async function submit(e) {
    e.preventDefault();
    setLoading(true);
    const svc = service;
    try {
      const res = await fetch(SERVICES[svc].endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(toPayload(forms[svc])),
      });
      const body = await res.json().catch(() => ({}));
      setResults((r) => ({
        ...r,
        [svc]: res.ok ? body : { ok: false, error: errorText(body), output: "" },
      }));
    } catch (err) {
      setResults((r) => ({
        ...r,
        [svc]: { ok: false, error: "Can't reach the backend. Is it running on port 8010?", output: "" },
      }));
    } finally {
      setLoading(false);
    }
  }

  return (
    <main>
      <header>
        <h1>IBM Cloud pricing</h1>
        <p>Runs the pricing scripts and shows the estimated cost.</p>
      </header>

      <nav className="tabs" role="tablist">
        {Object.entries(SERVICES).map(([k, v]) => (
          <button key={k} role="tab" aria-selected={service === k}
            className={service === k ? "active" : ""} onClick={() => setService(k)}>
            {v.label}
          </button>
        ))}
      </nav>

      <form className="card" onSubmit={submit}>
        <FormBody form={form} set={set} />
        <button className="primary" type="submit" disabled={loading}>
          {loading ? "Calculating… (can take a minute)" : "Calculate price"}
        </button>
      </form>

      {result && (
        <section className="card">
          {result.ok
            ? <Summary service={service} s={result.summary || {}} />
            : <div className="error"><strong>Couldn't get a price.</strong> {result.error}</div>}
          {result.output && (
            <details open={!result.ok}>
              <summary>Script output</summary>
              <pre>{result.output}</pre>
            </details>
          )}
        </section>
      )}
    </main>
  );
}
