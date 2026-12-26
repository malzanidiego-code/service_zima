import os, sys, json

def collect(val, out):
    if isinstance(val, dict):
        p, s, d = val.get("path"), val.get("size"), val.get("hash")
        if isinstance(p, str) and isinstance(s, (int, float)) and isinstance(d, str) and d:
            out.append((p, int(s), d))
        for c in val.values(): collect(c, out)
    elif isinstance(val, list):
        for c in val: collect(c, out)

def within(p, base):
    ap, ab = os.path.abspath(p), os.path.abspath(base)
    return ap == ab or ap.startswith(ab + os.sep)
def parse_to_file(json_in, json_out, path_a, path_b, single, limit=10000):
    with open(json_in, "r", encoding="utf-8") as f: payload = json.load(f)
    entries = []; collect(payload, entries); grouped = {}
    for fp, sz, dg in entries:
        if ".service_zima-quarantine" in fp.split(os.sep): continue
        if single and within(fp, path_a):
            grouped.setdefault((sz, dg), {"paths_a": [], "paths_b": []})["paths_a"].append(os.path.relpath(fp, path_a))
        elif not single:
            if within(fp, path_a): grouped.setdefault((sz, dg), {"paths_a": [], "paths_b": []})["paths_a"].append(os.path.relpath(fp, path_a))
            elif within(fp, path_b): grouped.setdefault((sz, dg), {"paths_a": [], "paths_b": []})["paths_b"].append(os.path.relpath(fp, path_b))
    res = []
    for (sz, dg), ps in grouped.items():
        if single:
            o = sorted(set(ps["paths_a"]), key=str.lower)
            if len(o) > 1: res.append({"size": sz, "digest": dg, "paths_a": [o[0]], "paths_b": o[1:]})
        elif ps["paths_a"] and ps["paths_b"]:
            res.append({"size": sz, "digest": dg, "paths_a": sorted(set(ps["paths_a"]), key=str.lower), "paths_b": sorted(set(ps["paths_b"]), key=str.lower)})
    res.sort(key=lambda i: (-i["size"], i["paths_a"][0].lower()))
    with open(json_out, "w", encoding="utf-8") as f: json.dump({"count": len(entries), "results": res[:limit]}, f)

if __name__ == "__main__":
    parse_to_file(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4] or None, sys.argv[5] == "1")
