#!/usr/bin/env python3
"""Can the committed derived data, and the carts, be rebuilt from inputs + decisions?

docs/archive/plan_vanilla_and_recipes.md M0.  Driven by data/<game>/provenance.json:

  1. `git worktree add` a scratch checkout of REV (default HEAD; a checkout,
     never symlinks: builds write through symlinks into the main tree).
  2. Check that every tracked file under data/<game>/ matches exactly one
     provenance class.
  3. Keep a copy of every committed 'derived' file (the reference), and build
     the reference carts from the committed state.
  4. Delete every 'derived' file (room dirs are kept: the room recipes iterate
     them), run the 'rebuild' steps in order, and build the carts again.
  5. Compare each derived file by content (PNG by pixels, JSON by value,
     .objimg record by record) and each cart byte for byte.  Write
     report.md + report.json in the work dir.

Nothing in the main tree is touched.  Uncommitted changes in the main tree
are NOT tested: the worktree is REV.

  python3 tools/checks/verify_repro.py --game mi1-ega                 # all carts
  python3 tools/checks/verify_repro.py --game mi1-ega --carts cart1   # faster
  python3 tools/checks/verify_repro.py --game mi1-ega --keep          # keep the worktree
  python3 tools/checks/verify_repro.py --game mi1-ega --ref-from-main \
      --unpack-src ~/path/to/originals   # a fresh install vs this tree

Takes about 30 minutes for MI1 (the rebake runs half the CPU cores wide;
room 59 alone bakes for ~10 of them).  Exit status: 0 when every
derived file and cart is reproduced (identical, or equal in content), 1 when
residuals remain, 2 when a rebuild step fails.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import fnmatch
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = ROOT
sys.path.insert(0, str(ROOT / "tools"))


# ----------------------------------------------------------------- classes --
def glob_match(rel, pattern):
    """fnmatch where '*' stays inside one path segment and '**' spans any."""
    if "**" in pattern:
        head = pattern.split("**", 1)[0]
        return rel.startswith(head)
    rp, pp = rel.split("/"), pattern.split("/")
    return len(rp) == len(pp) and all(fnmatch.fnmatchcase(a, b) for a, b in zip(rp, pp))


def classify(rel, classes):
    hits = [name for name, c in classes.items()
            if any(glob_match(rel, g) for g in c["globs"])]
    # 'junk' names single stale files inside dirs that 'derived' globs whole.
    return ["junk"] if "junk" in hits else hits


def tracked_files(tree, game):
    out = subprocess.run(["git", "-C", str(tree), "ls-files", "-z", f"data/{game}"],
                         capture_output=True, check=True).stdout
    pre = f"data/{game}/"
    return sorted(p.decode("utf-8", "surrogateescape")[len(pre):]
                  for p in out.split(b"\0") if p)


# ---------------------------------------------------------------- compare --
def kind_of(rel):
    """'rooms/room_033_archway/room_033_archway.bundle' -> 'rooms/*/R.bundle'."""
    parts = rel.split("/")
    if parts[0] == "rooms" and len(parts) == 3:
        name = parts[2].replace(parts[1], "R")
        return f"rooms/*/{name}"
    return rel


def same_pixels(a, b):
    from PIL import Image
    ia, ib = Image.open(a), Image.open(b)
    if ia.size != ib.size:
        return False, f"size {ia.size} vs {ib.size}"
    if ia.convert("RGBA").tobytes() == ib.convert("RGBA").tobytes():
        return True, ""
    pa, pb = ia.convert("RGBA").getdata(), ib.convert("RGBA").getdata()
    n = sum(1 for x, y in zip(pa, pb) if x != y)
    return False, f"{n} of {ia.size[0] * ia.size[1]} pixels differ"


def objimg_diff(a, b):
    import gen_object_patches as gop
    _, ra = gop.parse_sidecar(a.read_bytes())
    _, rb = gop.parse_sidecar(b.read_bytes())
    da = {r["obj_id"]: r for r in ra}
    db = {r["obj_id"]: r for r in rb}
    only_ref = sorted(set(da) - set(db))
    only_new = sorted(set(db) - set(da))
    changed = sorted(i for i in set(da) & set(db)
                     if json.dumps(da[i], sort_keys=True) != json.dumps(db[i], sort_keys=True))
    if not (only_ref or only_new or changed):
        return True, "same records"

    def ids(xs):
        s = ",".join(map(str, xs[:12]))
        return s + (f",… ({len(xs)})" if len(xs) > 12 else "")
    notes = []
    if only_ref:
        notes.append(f"only in reference: {ids(only_ref)}")
    if only_new:
        notes.append(f"only rebuilt: {ids(only_new)}")
    if changed:
        notes.append(f"records differ: {ids(changed)}")
    return False, "; ".join(notes)


def compare(ref, new):
    """(verdict, note): identical | equal (content) | differs."""
    if ref.is_symlink() or new.is_symlink():
        ta = os.readlink(ref) if ref.is_symlink() else None
        tb = os.readlink(new) if new.is_symlink() else None
        return ("identical", f"symlink -> {ta}") if ta == tb else ("differs", f"symlink {ta} vs {tb}")
    ba, bb = ref.read_bytes(), new.read_bytes()
    if ba == bb:
        return "identical", ""
    suf = ref.suffix.lower()
    try:
        if suf == ".png":
            ok, note = same_pixels(ref, new)
            return ("equal", "same pixels") if ok else ("differs", note)
        if suf == ".json":
            ja, jb = json.loads(ba), json.loads(bb)
            if ja == jb:
                return "equal", "same JSON value"
            if isinstance(ja, dict) and isinstance(jb, dict):
                keys = sorted(k for k in set(ja) | set(jb) if ja.get(k) != jb.get(k))
                return "differs", "keys: " + ", ".join(map(str, keys[:10]))
            if isinstance(ja, list) and isinstance(jb, list):
                return "differs", f"{len(ja)} vs {len(jb)} entries"
            return "differs", ""
        if suf == ".objimg":
            ok, note = objimg_diff(ref, new)
            return ("equal", note) if ok else ("differs", note)
    except Exception as e:  # a parse failure is itself a finding
        return "differs", f"compare failed: {e}"
    return "differs", f"{len(ba)} vs {len(bb)} B"


def cart_compare(a, b):
    if not a.exists() or not b.exists():
        return "missing", f"reference {'ok' if a.exists() else 'MISSING'}, rebuilt {'ok' if b.exists() else 'MISSING'}"
    da, db = a.read_bytes(), b.read_bytes()
    if da == db:
        return "identical", f"{len(da)} B"
    # EasyFlash CRT: 64-byte header, then CHIP packets of 16 + 8192 bytes.
    def chips(d):
        out, p = {}, 64
        while p + 16 <= len(d):
            size = int.from_bytes(d[p + 4:p + 8], "big")
            bank = int.from_bytes(d[p + 10:p + 12], "big")
            addr = int.from_bytes(d[p + 12:p + 14], "big")
            out[(bank, addr)] = d[p + 16:p + size]
            p += size
        return out
    ca, cb = chips(da), chips(db)
    diff = sorted({k for k in set(ca) | set(cb) if ca.get(k) != cb.get(k)})
    banks = sorted({b for b, _ in diff})
    note = f"{len(diff)} of {len(ca)} chips differ ({len(banks)} banks)"
    fa, fb = a.with_name(a.stem + ".freemap.json"), b.with_name(b.stem + ".freemap.json")
    if fa.exists() and fb.exists():
        # The packer's own free-space count; a $FF byte count is not one.
        la = sum(g[2] for g in json.loads(fa.read_text())["leftover"])
        lb = sum(g[2] for g in json.loads(fb.read_text())["leftover"])
        note += f"; free (freemap leftover) reference {la} B, rebuilt {lb} B ({lb - la:+d})"
    return "differs", note


def compare_all(report, work, gdir, classes, derived, carts):
    ref = work / "ref"
    report["files"], report["cart_results"] = [], {}
    rebuilt = {p.relative_to(gdir).as_posix() for p in gdir.rglob("*")
               if (p.is_file() or p.is_symlink())
               and classify(p.relative_to(gdir).as_posix(), classes) == ["derived"]}
    for rel in sorted(set(derived) | rebuilt):
        a, b = ref / rel, gdir / rel
        if not os.path.lexists(b):
            v, note = "missing", "not rebuilt"
        elif not os.path.lexists(a):
            v, note = "extra", "rebuilt, not committed"
        else:
            v, note = compare(a, b)
        report["files"].append({"path": rel, "kind": kind_of(rel), "verdict": v, "note": note})
    for cart in carts:
        v, note = cart_compare(work / "carts_ref" / f"{cart}.crt", work / "carts_new" / f"{cart}.crt")
        report["cart_results"][cart] = {"verdict": v, "note": note}
    mark_known(report, gdir)


def mark_known(report, gdir):
    """Tag each residual with the provenance.json known_residuals entry that
    explains it; untagged residuals are NEW (a regression or a new finding)."""
    known = json.loads((gdir / "provenance.json").read_text()).get("known_residuals", [])
    for f in report["files"]:
        f.pop("known", None)
        if f["verdict"] in ("identical", "equal"):
            continue
        for k in known:
            if any(glob_match(f["path"], g) for g in k["globs"]):
                f["known"] = f"{k['plan']}: {k['why']}"
                break


def compare_only(work, game):
    """Recompute the comparison in a kept work dir with the CURRENT provenance
    classes and compare code (no rebuild)."""
    report = json.loads((work / "report.json").read_text())
    gdir = work / "tree" / "data" / game
    if not gdir.exists():
        sys.exit(f"{gdir}: no kept tree (run with --keep first)")
    classes = json.loads((ROOT / "data" / game / "provenance.json").read_text())["classes"]
    ref = work / "ref"
    derived = sorted(p.relative_to(ref).as_posix() for p in ref.rglob("*")
                     if (p.is_file() or p.is_symlink())
                     and classify(p.relative_to(ref).as_posix(), classes) == ["derived"])
    compare_all(report, work, gdir, classes, derived, report["carts"])
    (work / "report.json").write_text(json.dumps(report, indent=1) + "\n")
    write_markdown(work / "report.md", report)
    print(f"report: {work / 'report.md'}")


# -------------------------------------------------------------------- run --
def sh(cmd, cwd, log, env):
    t0 = time.time()
    with open(log, "w") as f:
        r = subprocess.run(cmd, shell=True, cwd=cwd, env=env, stdout=f,
                           stderr=subprocess.STDOUT, executable="/bin/bash")
    return r.returncode, time.time() - t0


def build_carts(tree, game, carts, dest, logs, env, tag):
    dest.mkdir(parents=True, exist_ok=True)
    out = {}
    for cart in carts:
        crt = tree / "build" / game / f"{cart}.crt"
        if crt.exists():
            crt.unlink()
        rc, dt = sh(f"make -C src GAME={game} CART={cart}", tree,
                    logs / f"{tag}_make_{cart}.log", env)
        print(f"  {tag} {cart}: make exit {rc} ({dt:.0f} s)", flush=True)
        if rc == 0 and crt.exists():
            shutil.copy2(crt, dest / f"{cart}.crt")
            fm = crt.with_name(f"{cart}.freemap.json")
            if fm.exists():
                shutil.copy2(fm, dest / fm.name)
            lbl = tree / "src" / "game.lbl"
            if lbl.exists():
                shutil.copy2(lbl, dest / f"{cart}.lbl")
        out[cart] = rc
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--game", default=os.environ.get("SCUMM64_GAME", os.environ.get("MI64_GAME", "mi1-ega")))
    ap.add_argument("--rev", default="HEAD")
    ap.add_argument("--carts", default=None,
                    help="comma list (default: provenance.json 'carts')")
    ap.add_argument("--work", default=None,
                    help="work dir (default build/verify_repro/<game>)")
    ap.add_argument("--keep", action="store_true", help="keep the worktree afterwards")
    ap.add_argument("--overlay", action="append", default=[], metavar="PATH",
                    help="copy this file from the main working tree into the worktree "
                         "before anything runs (test an uncommitted fix; repeatable)")
    ap.add_argument("--vanilla", action="store_true",
                    help="vanilla build: also delete provenance.json vanilla.drop (the recipe "
                         "files), rebuild, build the carts; no comparison with the committed state "
                         "(work dir build/verify_repro/<game>-vanilla)")
    ap.add_argument("--unpack-src", metavar="DIR",
                    help="replace the committed unpacked/ with tools/unpack/unpack_v4.py's output "
                         "from the original game files in DIR")
    ap.add_argument("--ref-from-main", action="store_true",
                    help="reference = the main tree's derived files (tracked or not) and "
                         "unpacked/, copied into the worktree: derived data is no longer "
                         "committed, so without this the reference is empty")
    ap.add_argument("--compare-only", action="store_true",
                    help="recompute report.md from a --keep work dir (no rebuild)")
    ap.add_argument("--classify-only", action="store_true",
                    help="only check the provenance classes against the main tree's tracked files")
    args = ap.parse_args()

    prov_path = ROOT / "data" / args.game / "provenance.json"
    if not prov_path.exists() or "classes" not in json.loads(prov_path.read_text()):
        sys.exit(f"{args.game}: no file classes in data/{args.game}/provenance.json, "
                 "so nothing to verify (make derived still rebuilds it)")

    if args.classify_only:
        classes = json.loads((ROOT / "data" / args.game / "provenance.json").read_text())["classes"]
        files = tracked_files(ROOT, args.game)
        if "provenance.json" not in files:
            files.append("provenance.json")
        count, bad = Counter(), []
        for rel in files:
            cl = classify(rel, classes)
            count[cl[0] if len(cl) == 1 else ("UNCLASSIFIED" if not cl else "AMBIGUOUS")] += 1
            if len(cl) != 1:
                bad.append((rel, cl))
        print(dict(count))
        for rel, cl in bad:
            print(f"  {rel}: {cl or 'no class'}")
        sys.exit(1 if bad else 0)

    work = Path(args.work) if args.work else \
        ROOT / "build" / "verify_repro" / (args.game + ("-vanilla" if args.vanilla else ""))
    if args.compare_only:
        return compare_only(work, args.game)
    if args.vanilla:
        # Every step and cart build below inherits it: source_patches.py then
        # applies only the "port" patches (plan_vanilla_and_recipes.md M4).
        os.environ["SCUMM64_VANILLA"] = os.environ["MI64_VANILLA"] = "1"
    if work.exists():
        wt = work / "tree"
        if wt.exists():
            subprocess.run(["git", "-C", str(ROOT), "worktree", "remove", "--force", str(wt)],
                           capture_output=True)
        shutil.rmtree(work)
    work.mkdir(parents=True)
    tree, logs = work / "tree", work / "logs"
    logs.mkdir()

    rev = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", args.rev],
                         capture_output=True, text=True, check=True).stdout.strip()
    print(f"verify_repro: {args.game} at {rev} -> {work}", flush=True)
    subprocess.run(["git", "-C", str(ROOT), "worktree", "add", "--detach", str(tree), rev],
                   check=True, capture_output=True)
    # Git-ignored build tools a fresh checkout has to provide itself
    # (docs/getting_started.md); copied so the scratch build can run.
    for rel in ("tools/third_party/png2prg", "tools/node_modules"):
        src, dst = ROOT / rel, tree / rel
        if src.exists() and not dst.exists():
            if src.is_dir():
                shutil.copytree(src, dst, symlinks=True)
            else:
                shutil.copy2(src, dst)
    for rel in args.overlay:
        shutil.copy2(ROOT / rel, tree / rel)
        print(f"  overlay: {rel} from the working tree", flush=True)
    report_overlay = list(args.overlay)
    gdir = tree / "data" / args.game
    if not (gdir / "provenance.json").exists():
        # REV predates the file: test REV's data with the main tree's classes.
        shutil.copy2(prov_path, gdir / "provenance.json")
        print("  provenance.json taken from the main tree (not in REV)", flush=True)
    prov = json.loads((gdir / "provenance.json").read_text())
    classes = prov["classes"]
    carts = args.carts.split(",") if args.carts else prov.get("carts", ["cart1"])
    env = dict(os.environ, SCUMM64_GAME=args.game,
               PATH=f"{tree / 'tools' / 'node_modules' / '.bin'}:{os.environ['PATH']}")
    env.pop("SCUMM64_CART", None)
    report = {"game": args.game, "rev": rev, "carts": carts, "steps": [], "files": [],
              "unclassified": [], "ambiguous": [], "kept": {}, "cart_results": {},
              "overlay": report_overlay, "vanilla": args.vanilla,
              "unpack_src": args.unpack_src}

    try:
        # 2. classification
        files = tracked_files(tree, args.game)
        derived = []
        for rel in files:
            cl = classify(rel, classes)
            if not cl:
                report["unclassified"].append(rel)
            elif len(cl) > 1:
                report["ambiguous"].append([rel, cl])
            elif cl[0] == "derived":
                derived.append(rel)
            else:
                report["kept"].setdefault(cl[0], []).append(rel)
        print(f"  {len(files)} tracked files: {len(derived)} derived, "
              + ", ".join(f"{len(v)} {k}" for k, v in report["kept"].items())
              + f", {len(report['unclassified'])} unclassified", flush=True)

        if args.ref_from_main:
            mdir = ROOT / "data" / args.game
            n = 0
            for p in sorted(mdir.rglob("*")):
                rel = p.relative_to(mdir).as_posix()
                cl = classify(rel, classes)
                if (p.is_file() or p.is_symlink()) and cl and cl[0] in ("derived", "input"):
                    d = gdir / rel
                    d.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(p, d, follow_symlinks=False)
                    n += 1
                    if cl == ["derived"]:
                        derived.append(rel)
            if (mdir / ".derived_stack").exists():
                shutil.copy2(mdir / ".derived_stack", gdir / ".derived_stack")
            derived = sorted(set(derived))
            print(f"  reference: {n} derived + input files from the main tree", flush=True)

        # 3. reference: committed derived files + carts built from them
        ref = work / "ref"
        if not args.vanilla:
            for rel in derived:
                d = ref / rel
                d.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(gdir / rel, d, follow_symlinks=False)  # dangling links too
            report["ref_make"] = build_carts(tree, args.game, carts, work / "carts_ref", logs, env, "ref")

        # 3b. inputs from the original files / recipe removed (vanilla)
        if args.unpack_src:
            r = subprocess.run([sys.executable, "tools/unpack/unpack_v4.py", "--game", args.game,
                                "--src", args.unpack_src, "--out", str(gdir / "unpacked"), "--force"],
                               cwd=tree, env=env, capture_output=True, text=True)
            print("  " + (r.stdout.strip().splitlines() or ["unpack: no output"])[-1], flush=True)
            if r.returncode:
                raise SystemExit(f"unpack_v4 failed:\n{r.stderr}")
        if args.vanilla:
            dropped = []
            for g in prov.get("vanilla", {}).get("drop", []):
                for p in sorted(gdir.rglob("*")):
                    rel = p.relative_to(gdir).as_posix()
                    if (p.is_file() or p.is_symlink()) and glob_match(rel, g):
                        p.unlink()
                        dropped.append(rel)
            report["vanilla_dropped"] = dropped
            print(f"  vanilla: dropped {len(dropped)} recipe files", flush=True)

        # 4. delete derived (tracked and untracked), rebuild
        n = 0
        for p in sorted(gdir.rglob("*")):
            if p.is_file() or p.is_symlink():
                rel = p.relative_to(gdir).as_posix()
                if "derived" in classify(rel, classes):
                    p.unlink()
                    n += 1
        bdir = tree / "build" / args.game
        if bdir.exists():
            shutil.rmtree(bdir)
        print(f"  deleted {n} derived files", flush=True)
        from rebuild_derived import run_steps  # the same runner as `make derived`
        report["steps"] = run_steps(tree, args.game, prov["rebuild"], logs,
                                    echo=lambda m: print(m, flush=True))
        if report["steps"] and report["steps"][-1]["exit"] != 0:
            report["failed_step"] = report["steps"][-1]["name"]
        if "failed_step" not in report:
            report["new_make"] = build_carts(tree, args.game, carts, work / "carts_new", logs, env, "new")

        # 5. compare.  Derived files are compared in their state after the LAST
        # cart build.
        if args.vanilla:
            for cart in carts:
                fm = work / "carts_new" / f"{cart}.freemap.json"
                free = (sum(g[2] for g in json.loads(fm.read_text())["leftover"])
                        if fm.exists() else None)
                ok = (work / "carts_new" / f"{cart}.crt").exists()
                report["cart_results"][cart] = {"verdict": "built" if ok else "missing",
                                                "note": f"free (freemap leftover) {free} B" if ok else ""}
        else:
            compare_all(report, work, gdir, classes, derived, carts)
    finally:
        (work / "report.json").write_text(json.dumps(report, indent=1) + "\n")
        write_markdown(work / "report.md", report)
        if not args.keep:
            subprocess.run(["git", "-C", str(ROOT), "worktree", "remove", "--force", str(tree)],
                           capture_output=True)
    print(f"report: {work / 'report.md'}")
    if "failed_step" in report:
        sys.exit(2)
    if args.vanilla:
        sys.exit(0 if all(r["verdict"] == "built" for r in report["cart_results"].values()) else 1)
    # Known residuals are expected; carts differ as long as any residual is
    # left, so they gate only once no known residual remains.
    new = [f for f in report["files"]
           if f["verdict"] not in ("identical", "equal") and not f.get("known")]
    known_left = any(f.get("known") for f in report["files"])
    bad_carts = [c for c, r in report["cart_results"].items() if r["verdict"] != "identical"]
    sys.exit(1 if new or report["unclassified"] or (bad_carts and not known_left) else 0)


def write_markdown(path, r):
    L = [f"# verify_repro{' (VANILLA)' if r.get('vanilla') else ''}: {r['game']} at {r['rev']}", ""]
    if r.get("unpack_src"):
        L += [f"unpacked/ rebuilt by tools/unpack/unpack_v4.py from `{r['unpack_src']}`.", ""]
    if r.get("vanilla_dropped"):
        L += [f"Vanilla: {len(r['vanilla_dropped'])} recipe files dropped.", ""]
    if r.get("overlay"):
        L += ["Overlaid from the working tree: " + ", ".join(f"`{p}`" for p in r["overlay"]), ""]
    if r.get("failed_step"):
        L += [f"**Rebuild step `{r['failed_step']}` FAILED** (logs/step_{r['failed_step']}.log).", ""]
    L += ["## Steps", "", "| step | exit | seconds |", "|---|---|---|"]
    L += [f"| {s['name']} | {s['exit']} | {s['seconds']} |" for s in r["steps"]]
    L += ["", "## Carts", "", "| cart | result | detail |", "|---|---|---|"]
    L += [f"| {c} | {x['verdict']} | {x['note']} |" for c, x in r["cart_results"].items()]
    files = r["files"]
    if files:
        L += ["", "## Derived files by kind", "",
              "| kind | identical | equal | differs | missing | extra |", "|---|---|---|---|---|---|"]
        by = defaultdict(Counter)
        for f in files:
            by[f["kind"]][f["verdict"]] += 1
        for k in sorted(by):
            c = by[k]
            L.append(f"| `{k}` | {c['identical']} | {c['equal']} | {c['differs']} | {c['missing']} | {c['extra']} |")
        res = [f for f in files if f["verdict"] not in ("identical", "equal")]
        new = [f for f in res if not f.get("known")]
        L += ["", f"## NEW residuals ({len(new)})", "",
              "Not explained by provenance.json `known_residuals`: a regression or a new finding.", ""]
        L += [f"- `{f['path']}`: **{f['verdict']}** {f['note']}" for f in new] or ["None."]
        by_reason = defaultdict(list)
        for f in res:
            if f.get("known"):
                by_reason[f["known"]].append(f)
        L += ["", f"## Known residuals ({len(res) - len(new)})", ""]
        for why, fs in by_reason.items():
            L += [f"- **{why}**"]
            L += [f"  - `{f['path']}`: {f['verdict']} {f['note']}" for f in fs]
    if r["unclassified"] or r["ambiguous"]:
        L += ["", "## Provenance gaps", ""]
        L += [f"- unclassified: `{p}`" for p in r["unclassified"]]
        L += [f"- ambiguous: `{p}` in {c}" for p, c in r["ambiguous"]]
    L += ["", "## Kept (not rebuilt)", ""]
    for k, v in r["kept"].items():
        shown = ", ".join(f"`{x}`" for x in v[:8]) + (f", … ({len(v)})" if len(v) > 8 else "")
        L.append(f"- **{k}** ({len(v)}): {shown}")
    path.write_text("\n".join(L) + "\n")


if __name__ == "__main__":
    main()
