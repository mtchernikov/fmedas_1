
import io
import re
import json
from typing import List, Dict, Tuple, Optional, Set
import streamlit as st
import pandas as pd

# Optional parsers
try:
    import sexpdata as sx
except Exception:
    sx = None

try:
    from lxml import etree as ET
except Exception:
    ET = None

# Optional image annotate
try:
    from streamlit_drawable_canvas import st_canvas
except Exception:
    st_canvas = None

st.set_page_config(page_title="FMEDA Builder (KiCad/Netlist + Hazard)", layout="wide")

# -------------------------------
# Utility functions
# -------------------------------

def normalize_type_from_lib_id(lib_id: str) -> str:
    if not lib_id:
        return "Unknown"
    lid = lib_id.lower()
    if "device:r" in lid or lid.endswith(":r") or ":res" in lid:
        return "Resistor"
    if "device:c" in lid or lid.endswith(":c"):
        return "Capacitor"
    if "device:l" in lid or lid.endswith(":l"):
        return "Inductor"
    if "device:d" in lid or ":diode" in lid or lid.endswith(":d"):
        return "Diode"
    if "opamp" in lid or "op-amp" in lid or "op_amp" in lid:
        return "OpAmp"
    if "q_" in lid or ":q" in lid or "bjt" in lid:
        return "BJT"
    if ":m" in lid or "mosfet" in lid or "nmos" in lid or "pmos" in lid:
        return "MOSFET"
    if "u" in lid or "micro" in lid or "mcu" in lid or "stm32" in lid or "mpu" in lid:
        return "IC"
    return "Other"

def normalize_type_from_ref(ref: str) -> str:
    if not ref:
        return "Unknown"
    p = ref.strip().upper()
    if p.startswith("R"):
        return "Resistor"
    if p.startswith("C"):
        return "Capacitor"
    if p.startswith("L"):
        return "Inductor"
    if p.startswith("D") or p.startswith("Z"):
        return "Diode"
    if p.startswith("Q"):
        return "BJT"
    if p.startswith("M"):
        return "MOSFET"
    if p.startswith("U") or p.startswith("IC") or p.startswith("A"):
        return "IC"
    return "Other"

# -------------------------------
# KiCad .kicad_sch parser (v6+)
# -------------------------------

def parse_kicad_sch(file_bytes: bytes) -> List[Dict]:
    text = file_bytes.decode("utf-8", errors="ignore")
    out = []
    if sx is None:
        sym_blocks = re.findall(r'\(symbol\b.*?\)\s*\)', text, flags=re.DOTALL)
        for blk in sym_blocks:
            ref = val = lib_id = fp = ds = None
            m = re.search(r'\(lib_id\s+"([^"]+)"\)', blk)
            if m:
                lib_id = m.group(1)
            for prop, tgt in [("Reference","ref"),("Value","val"),("Footprint","fp"),("Datasheet","ds")]:
                m = re.search(r'\(property\s+"%s"\s+"([^"]*)"' % prop, blk)
                if m:
                    if tgt=="ref": ref = m.group(1)
                    elif tgt=="val": val = m.group(1)
                    elif tgt=="fp": fp = m.group(1)
                    elif tgt=="ds": ds = m.group(1)
            ctype = normalize_type_from_lib_id(lib_id) if lib_id else normalize_type_from_ref(ref or "")
            out.append({"ref":ref or "", "value":val or "", "lib_id":lib_id or "", "type":ctype, "footprint":fp or "", "datasheet":ds or ""})
        return out

    try:
        sexp = sx.loads(text)
    except Exception as e:
        st.warning(f"Failed to parse S-expression: {e}. Falling back to regex (less reliable).")
        return _regex_fallback_kicad_sch(file_bytes)

    def walk(node):
        if isinstance(node, list) and node:
            head = node[0]
            if isinstance(head, sx.Symbol) and head.value() == "symbol":
                yield node
            for child in node:
                if isinstance(child, list):
                    yield from walk(child)

    for sym in walk(sexp):
        ref = value = lib_id = fp = ds = None
        for item in sym[1:]:
            if isinstance(item, list) and item:
                if isinstance(item[0], sx.Symbol):
                    key = item[0].value()
                    if key == "lib_id" and len(item) >= 2 and isinstance(item[1], str):
                        lib_id = item[1]
                    elif key == "property" and len(item) >= 3 and isinstance(item[1], str) and isinstance(item[2], str):
                        pname, pval = item[1], item[2]
                        if pname == "Reference":
                            ref = pval
                        elif pname == "Value":
                            value = pval
                        elif pname == "Footprint":
                            fp = pval
                        elif pname == "Datasheet":
                            ds = pval
        ctype = normalize_type_from_lib_id(lib_id) if lib_id else normalize_type_from_ref(ref or "")
        out.append({"ref":ref or "", "value":value or "", "lib_id":lib_id or "", "type":ctype, "footprint":fp or "", "datasheet":ds or ""})
    return out

def _regex_fallback_kicad_sch(file_bytes: bytes) -> List[Dict]:
    text = file_bytes.decode("utf-8", errors="ignore")
    out = []
    sym_blocks = re.findall(r'\(symbol\b.*?\)\s*\)', text, flags=re.DOTALL)
    for blk in sym_blocks:
        ref = val = lib_id = fp = ds = None
        m = re.search(r'\(lib_id\s+"([^"]+)"\)', blk)
        if m:
            lib_id = m.group(1)
        for prop, tgt in [("Reference","ref"),("Value","val"),("Footprint","fp"),("Datasheet","ds")]:
            m = re.search(r'\(property\s+"%s"\s+"([^"]*)"' % prop, blk)
            if m:
                if tgt=="ref": ref = m.group(1)
                elif tgt=="val": val = m.group(1)
                elif tgt=="fp": fp = m.group(1)
                elif tgt=="ds": ds = m.group(1)
        ctype = normalize_type_from_lib_id(lib_id) if lib_id else normalize_type_from_ref(ref or "")
        out.append({"ref":ref or "", "value":val or "", "lib_id":lib_id or "", "type":ctype, "footprint":fp or "", "datasheet":ds or ""})
    return out

# -------------------------------
# KiCad netlist XML parser
# -------------------------------

def parse_kicad_netlist_xml(file_bytes: bytes):
    if ET is None:
        st.error("lxml is not available; cannot parse XML netlist.")
        return [], {}
    tree = ET.fromstring(file_bytes)
    comps = []
    nets = {}
    for comp in tree.xpath(".//components/comp"):
        ref = comp.attrib.get("ref","")
        value = (comp.findtext("value") or "").strip()
        lib = ""
        libsrc = comp.find("libsource")
        if libsrc is not None:
            lib = f'{libsrc.attrib.get("lib","")}:{libsrc.attrib.get("part","")}'
        ctype = normalize_type_from_lib_id(lib) if lib else normalize_type_from_ref(ref)
        comps.append({"ref":ref, "value":value, "lib_id":lib, "type":ctype, "footprint":"", "datasheet":""})
    for net in tree.xpath(".//nets/net"):
        name = (net.attrib.get("name") or net.attrib.get("code") or "NET").strip()
        nodes = []
        for node in net.findall("node"):
            nodes.append((node.attrib.get("ref",""), node.attrib.get("pin","")))
        nets[name] = nodes
    return comps, nets

# -------------------------------
# Very light SPICE-like netlist parser
# -------------------------------

def parse_spice_netlist(file_bytes: bytes):
    text = file_bytes.decode("utf-8", errors="ignore")
    comps = []
    nets = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("*") or line.startswith(";") or line.startswith("."):
            continue
        toks = re.split(r"\s+", line)
        name = toks[0]
        ref = name
        if not name:
            continue
        prefix = name[0].upper()
        if prefix == "R":
            ctype = "Resistor"; nets_list = toks[1:3]; value = toks[3] if len(toks) > 3 else ""
        elif prefix == "C":
            ctype = "Capacitor"; nets_list = toks[1:3]; value = toks[3] if len(toks) > 3 else ""
        elif prefix == "L":
            ctype = "Inductor"; nets_list = toks[1:3]; value = toks[3] if len(toks) > 3 else ""
        elif prefix == "D":
            ctype = "Diode"; nets_list = toks[1:3]; value = toks[3] if len(toks) > 3 else ""
        elif prefix == "Q":
            ctype = "BJT"; nets_list = toks[1:4]; value = toks[4] if len(toks) > 4 else ""
        elif prefix == "M":
            ctype = "MOSFET"; nets_list = toks[1:5]; value = toks[5] if len(toks) > 5 else ""
        else:
            ctype = "Other"; nets_list = toks[1:3]; value = " ".join(toks[3:]) if len(toks) > 3 else ""
        comps.append({"ref":ref, "value":value, "lib_id":"", "type":ctype, "footprint":"", "datasheet":""})
        for n in nets_list:
            nets.setdefault(n, []).append((ref, ""))
    return comps, nets

# -------------------------------
# Failure library
# -------------------------------

DEFAULT_LIBRARY = pd.DataFrame([
    ["Resistor","Open",0.6, 5.0],
    ["Resistor","Short",0.2, 5.0],
    ["Resistor","Drift_High",0.1, 5.0],
    ["Resistor","Drift_Low",0.1, 5.0],

    ["Capacitor","Open",0.5, 15.0],
    ["Capacitor","Short",0.4, 15.0],
    ["Capacitor","Drift_Capacitance",0.1, 15.0],

    ["Diode","Open",0.4, 8.0],
    ["Diode","Short",0.4, 8.0],
    ["Diode","Leakage_Increase",0.2, 8.0],

    ["BJT","Open",0.3, 10.0],
    ["BJT","Short",0.4, 10.0],
    ["BJT","Gain_Shift",0.3, 10.0],

    ["MOSFET","Open",0.3, 10.0],
    ["MOSFET","Short",0.4, 10.0],
    ["MOSFET","Threshold_Shift",0.3, 10.0],

    ["Inductor","Open",0.6, 6.0],
    ["Inductor","Short",0.2, 6.0],
    ["Inductor","Inductance_Drift",0.2, 6.0],

    ["OpAmp","Open",0.2, 12.0],
    ["OpAmp","Short",0.2, 12.0],
    ["OpAmp","Offset_Shift",0.6, 12.0],

    ["IC","Open",0.2, 25.0],
    ["IC","Short",0.3, 25.0],
    ["IC","Functional_Failure",0.5, 25.0],

    ["Other","Open",0.4, 10.0],
    ["Other","Short",0.4, 10.0],
    ["Other","Param_Shift",0.2, 10.0],
], columns=["type","failure_mode","mode_share","lambda_fit"])

DEFAULT_LIBRARY_NOTE = (
    "Numbers are placeholders. Replace with qualified data (SN29500, IEC TR 62380, FIDES, field data)."
)

def load_failure_library(uploaded: Optional[bytes]) -> pd.DataFrame:
    if not uploaded:
        return DEFAULT_LIBRARY.copy()
    try:
        df = pd.read_csv(io.BytesIO(uploaded))
    except Exception:
        try:
            df = pd.read_excel(io.BytesIO(uploaded))
        except Exception as e:
            st.error(f"Could not read failure library file: {e}")
            return DEFAULT_LIBRARY.copy()
    needed = {"type","failure_mode","mode_share"}
    cols_map = {c.lower(): c for c in df.columns}
    if not needed.issubset(set(cols_map.keys())):
        st.error(f"Failure library must include columns: type, failure_mode, mode_share. Using defaults.")
        return DEFAULT_LIBRARY.copy()
    df = df.rename(columns={cols_map["type"]:"type",
                            cols_map["failure_mode"]:"failure_mode",
                            cols_map["mode_share"]:"mode_share"})
    if "lambda_fit" in cols_map:
        df = df.rename(columns={cols_map["lambda_fit"]:"lambda_fit"})
    else:
        if "lambda_fit" not in df.columns:
            df["lambda_fit"] = None
    df["type"] = df["type"].astype(str)
    df["failure_mode"] = df["failure_mode"].astype(str)
    df["mode_share"] = pd.to_numeric(df["mode_share"], errors="coerce").fillna(0.0).clip(0,1)
    if "lambda_fit" in df.columns:
        df["lambda_fit"] = pd.to_numeric(df["lambda_fit"], errors="coerce")
    return df

# -------------------------------
# FMEDA builder
# -------------------------------

def build_components_df(components: List[Dict]) -> pd.DataFrame:
    df = pd.DataFrame(components)
    if df.empty:
        return pd.DataFrame(columns=["ref","type","value","lib_id","footprint","datasheet"])
    def ref_key(r):
        m = re.match(r"([A-Za-z]+)(\d+)", str(r))
        if not m:
            return (str(r), 0)
        return (m.group(1), int(m.group(2)))
    df = df.sort_values(by="ref", key=lambda s: s.map(ref_key))
    return df[["ref","type","value","lib_id","footprint","datasheet"]]

def expand_fmeda(components_df: pd.DataFrame, lib_df: pd.DataFrame) -> pd.DataFrame:
    if components_df.empty:
        return pd.DataFrame(columns=["ref","type","value","failure_mode","mode_share","lambda_fit_type","lambda_fit_mode"])
    merged = components_df.merge(lib_df, on="type", how="left", suffixes=("","_lib"))
    merged.rename(columns={"lambda_fit":"lambda_fit_type"}, inplace=True)
    merged["lambda_fit_mode"] = merged["lambda_fit_type"] * merged["mode_share"]
    cols = ["ref","type","value","failure_mode","mode_share","lambda_fit_type","lambda_fit_mode"]
    return merged[cols]

def summarize_fmeda(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=["type","total_lambda_fit","count_components"])
    agg = df.groupby("type").agg(
        total_lambda_fit=("lambda_fit_mode", "sum"),
        count_components=("ref","nunique")
    ).reset_index()
    return agg

# -------------------------------
# Connectivity helpers
# -------------------------------

def build_ref_to_nets(nets: Dict[str, List[Tuple[str,str]]]) -> Dict[str, Set[str]]:
    ref2nets: Dict[str, Set[str]] = {}
    for net_name, nodes in nets.items():
        for ref, pin in nodes:
            ref2nets.setdefault(ref, set()).add(net_name)
    return ref2nets

# -------------------------------
# Hazard analysis: Unintended HIGH at target net
# -------------------------------

def detect_divider_around_out(ref2nets: Dict[str, Set[str]], nets: Dict[str, List[Tuple[str,str]]],
                              target_net: str, supplies: Set[str], grounds: Set[str]) -> Tuple[Set[str], Set[str]]:
    upper, lower = set(), set()
    for ref, nset in ref2nets.items():
        if target_net in nset and ref.upper().startswith("R"):
            other_nets = set(nset) - {target_net}
            for on in other_nets:
                if on in supplies: upper.add(ref)
                if on in grounds: lower.add(ref)
    return upper, lower

def failure_can_force_high(ref: str, ctype: str, failure_mode: str, ref2nets: Dict[str, Set[str]],
                           target_net: str, supplies: Set[str], grounds: Set[str],
                           upper_div: Set[str], lower_div: Set[str]) -> Tuple[str, str]:
    f = (failure_mode or "").lower()
    is_short = "short" in f
    is_open = "open" in f
    nets = ref2nets.get(ref, set())

    if is_short and target_net in nets and (nets & supplies):
        return "Yes", "Component short bridges target to supply."
    if ctype in {"IC","OpAmp","BJT","MOSFET","Other"} and is_short and target_net in nets and (nets & supplies):
        return "Yes", f"{ctype} short may tie OUT to supply internally."

    if ctype == "Resistor":
        if ref in upper_div and (is_short or "drift_high" in f):
            return "Yes", "Upper divider leg short/drift pulls OUT toward supply."
        if ref in lower_div and is_open:
            return "Yes", "Lower divider leg open leaves OUT pulled up to supply."
        if ref in lower_div and is_short:
            return "No", "Lower leg short pulls OUT to GND, not HIGH."
        if ref in upper_div and is_open:
            return "No", "Upper leg open disconnects supply from OUT."

    if ctype == "Capacitor" and is_short and target_net in nets and (nets & supplies):
        return "Yes", "Capacitor short ties OUT to supply."
    if ctype == "Diode" and is_short and target_net in nets and (nets & supplies):
        return "Yes", "Diode short ties OUT to supply."
    if ctype in {"MOSFET","BJT"} and is_short and target_net in nets and (nets & supplies):
        return "Yes", f"{ctype} short likely creates low-Z path from supply to OUT."

    if ctype in {"IC","OpAmp"} and any(k in f for k in ["functional","offset","gain","threshold"]):
        return "Unknown", "Functional/parametric shift—direction depends on design."

    return "Unknown", "No pattern matched; needs design context."

def hazard_analysis_unintended_high(fmeda_df: pd.DataFrame,
                                    nets: Dict[str, List[Tuple[str,str]]],
                                    target_net: str,
                                    supply_patterns: List[str],
                                    ground_patterns: List[str]) -> pd.DataFrame:
    if fmeda_df.empty or not nets:
        out = fmeda_df.copy()
        out["hazard_unintended_high"] = "Unknown"
        out["rationale"] = "No net connectivity available."
        return out

    all_nets = list(nets.keys())
    supplies = set([n for n in all_nets if any(s.lower() in n.lower() for s in supply_patterns)])
    grounds = set([n for n in all_nets if any(g.lower() in n.lower() for g in ground_patterns)])
    ref2nets = build_ref_to_nets(nets)
    upper_div, lower_div = detect_divider_around_out(ref2nets, nets, target_net, supplies, grounds)

    assessments, rationales = [], []
    for _, row in fmeda_df.iterrows():
        ref = row["ref"]; ctype = row["type"]; fm = row["failure_mode"]
        assess, why = failure_can_force_high(ref, ctype, fm, ref2nets, target_net, supplies, grounds, upper_div, lower_div)
        assessments.append(assess); rationales.append(why)

    out = fmeda_df.copy()
    out["hazard_unintended_high"] = assessments
    out["rationale"] = rationales
    return out

# -------------------------------
# UI
# -------------------------------

st.title("FMEDA Builder from Circuit Files + Hazard Check")
st.caption("Upload a KiCad schematic (.kicad_sch), KiCad netlist XML, or SPICE-like netlist. Optionally add a circuit image for documentation/annotation.")

with st.sidebar:
    st.header("1) Upload inputs")
    circuit_file = st.file_uploader("Circuit file (.kicad_sch / .xml / .net / .cir / .spice)", type=["kicad_sch","xml","net","cir","spice","asc","sch","txt"])
    optional_netlist = st.file_uploader("(Optional) Separate KiCad netlist XML for connectivity", type=["xml"])
    flib_file = st.file_uploader("(Optional) Failure rates & modes library (CSV or Excel)", type=["csv","xlsx","xls"])

    st.markdown("---")
    st.subheader("Circuit Image (optional)")
    circ_image = st.file_uploader("Upload schematic image (PNG/JPG/SVG)", type=["png","jpg","jpeg","svg"])

    if circ_image is not None:
        st.image(circ_image, caption="Uploaded circuit image", use_column_width=True)
        if st_canvas is not None:
            st.markdown("Annotate (optional):")
            canvas_result = st_canvas(
                fill_color="rgba(255, 165, 0, 0.3)",
                stroke_width=2,
                background_image=None,
                height=350,
                width=600,
                drawing_mode="rect",
                key="canvas",
            )
            if canvas_result.json_data is not None:
                st.session_state["annotations"] = canvas_result.json_data
                st.success("Annotations captured (rects).")
        else:
            st.info("Install `streamlit-drawable-canvas` to annotate directly in the app.")

    st.markdown("---")
    st.header("2) Safety Goal")
    target_net = st.text_input("Target net (e.g., OUT)", value="OUT")
    supply_patterns = st.text_input("Supply net patterns (comma-separated)", value="+5V, 5V, VDD, VCC, 3V3")
    ground_patterns = st.text_input("Ground net patterns (comma-separated)", value="GND, GNDA, AGND")

    st.markdown("> Hazard checked: **Unintended HIGH at target net** (e.g., OUT ≈ supply due to a single fault).")

    st.header("3) Actions")
    parse_btn = st.button("Parse, Build FMEDA & Analyze Hazard", type="primary")

# Load failure library
lib_df = load_failure_library(flib_file.getvalue() if flib_file is not None else None)

if parse_btn:
    components = []; nets = {}

    if circuit_file is None:
        st.error("Please upload a circuit file.")
        st.stop()

    name = circuit_file.name.lower()
    data = circuit_file.getvalue()

    if name.endswith(".kicad_sch") or name.endswith(".sch"):
        components = parse_kicad_sch(data)
        if optional_netlist is not None:
            try:
                comps2, nets = parse_kicad_netlist_xml(optional_netlist.getvalue())
                if not components and comps2:
                    components = comps2
            except Exception as e:
                st.warning(f"Could not parse optional netlist XML: {e}")
    elif name.endswith(".xml"):
        try:
            components, nets = parse_kicad_netlist_xml(data)
        except Exception as e:
            st.error(f"Failed to parse KiCad netlist XML: {e}")
            st.stop()
    else:
        components, nets = parse_spice_netlist(data)

    if not nets and optional_netlist is not None:
        try:
            _, nets = parse_kicad_netlist_xml(optional_netlist.getvalue())
        except Exception:
            nets = {}

    comp_df = build_components_df(components)
    st.subheader("Detected Components")
    st.dataframe(comp_df, use_container_width=True, hide_index=True)

    if comp_df.empty:
        st.info("No components detected. Prefer uploading a KiCad netlist XML for robust parsing.")
        st.stop()

    fmeda_df = expand_fmeda(comp_df, lib_df)

    safelist_sup = [s.strip() for s in (supply_patterns or "").split(",") if s.strip()]
    safelist_gnd = [s.strip() for s in (ground_patterns or "").split(",") if s.strip()]

    if nets:
        haz_df = hazard_analysis_unintended_high(
            fmeda_df, nets, target_net=target_net,
            supply_patterns=safelist_sup, ground_patterns=safelist_gnd
        )
    else:
        haz_df = fmeda_df.copy()
        haz_df["hazard_unintended_high"] = "Unknown"
        haz_df["rationale"] = "No net connectivity available."

    # Proximity tagging (target + supplies considered "safety-critical context")
    def analyze_proximity(nets, fmeda_df, safety_nets):
        if not nets or fmeda_df.empty or not safety_nets:
            fmeda_df["proximity_to_safety"] = "Unknown"
            return fmeda_df
        safety_set = set(safety_nets)
        comp_to_nets = {}
        for net_name, nodes in nets.items():
            for ref, pin in nodes:
                comp_to_nets.setdefault(ref, set()).add(net_name)
        direct = set([ref for ref, nset in comp_to_nets.items() if nset & safety_set])
        net_to_refs = {net: set(ref for ref, _ in nodes) for net, nodes in nets.items()}
        neighbors = set()
        for sn in safety_set:
            for ref in net_to_refs.get(sn, set()):
                neighbors.add(ref)
            for ref in net_to_refs.get(sn, set()):
                for net in comp_to_nets.get(ref, []):
                    neighbors |= net_to_refs.get(net, set())
        one_hop = neighbors - direct
        proximity = []
        for ref in fmeda_df["ref"]:
            if ref in direct:
                proximity.append("Direct_on_SafetyNet")
            elif ref in one_hop:
                proximity.append("OneHop_from_SafetyNet")
            else:
                proximity.append("Far")
        fmeda_df["proximity_to_safety"] = proximity
        return fmeda_df

    candidate_safety = set()
    if nets:
        for n in nets.keys():
            nl = n.lower()
            if any(s.lower() in nl for s in safelist_sup) or n == target_net:
                candidate_safety.add(n)
    haz_df = analyze_proximity(nets, haz_df, list(candidate_safety))

    st.subheader("FMEDA + Hazard Check")
    st.dataframe(haz_df, use_container_width=True)

    st.subheader("Summary by Type")
    summary_df = summarize_fmeda(haz_df)
    st.dataframe(summary_df, use_container_width=True)

    st.subheader("Likely Violators (Unintended HIGH)")
    violators = haz_df[haz_df["hazard_unintended_high"] == "Yes"][["ref","type","failure_mode","rationale"]]
    if not violators.empty:
        st.dataframe(violators, use_container_width=True, hide_index=True)
    else:
        st.info("No direct single-fault violators detected by heuristics. This does not prove absence of hazards.")

    csv_bytes = haz_df.to_csv(index=False).encode("utf-8")
    xls_buf = io.BytesIO()
    with pd.ExcelWriter(xls_buf, engine="openpyxl") as writer:
        haz_df.to_excel(writer, index=False, sheet_name="FMEDA_Hazard")
        summary_df.to_excel(writer, index=False, sheet_name="Summary")
        comp_df.to_excel(writer, index=False, sheet_name="Components")
        lib_df.to_excel(writer, index=False, sheet_name="Library_Used")
    xls_bytes = xls_buf.getvalue()

    st.download_button("Download FMEDA+Hazard as CSV", data=csv_bytes, file_name="fmeda_hazard.csv", mime="text/csv")
    st.download_button("Download FMEDA+Hazard as Excel", data=xls_bytes, file_name="fmeda_hazard.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    report = {
        "components_count": int(comp_df.shape[0]),
        "nets_count": int(len(nets)),
        "target_net": target_net,
        "supply_patterns": safelist_sup,
        "ground_patterns": safelist_gnd,
        "hazard_violators": violators.to_dict(orient="records") if not violators.empty else [],
        "notes": "Numbers are placeholders. Replace with qualified data.",
    }
    st.download_button("Download JSON Summary", data=json.dumps(report, indent=2).encode("utf-8"), file_name="fmeda_hazard_summary.json", mime="application/json")

else:
    st.info("Upload your circuit/netlist and optionally an image. Set the safety goal target net and patterns. Then click **Parse, Build FMEDA & Analyze Hazard**.")

st.divider()
st.markdown("**Disclaimer:** Heuristic hazard analysis. It flags straightforward single-fault shorts or divider-breaks that could pull the target net HIGH. Review and extend rules per your design.")
