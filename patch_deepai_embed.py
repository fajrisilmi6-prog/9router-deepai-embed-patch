#!/usr/bin/env python3
"""Install / reinstall the embedded DeepAI lane into a 9Router installation.

What this does (idempotent, fail-loud on missing anchors):
  1. Copies the DeepAI gateway bundle (server.js + src + public + node_modules)
     into <9router-app>/deepai/ (skipped/reused if already present unless --force).
  2. Overlays the lane-key-direct auth files (src/middleware/auth.js,
     src/api/anthropic.js) so a provider connection may present either a
     gateway sk- key OR a DeepAI lane key in 9Router's "Add API Key" field.
  3. Patches <9router-app>/custom-server.js to mount the embedded Express app
     at /deepai/ inside the SAME 9Router process/port (no extra listener).
     Fail-open: if the embedded app fails to start, stock 9Router is untouched.
  4. Patches the providers dashboard chunk so the deepai menu shows a
     "Get API Key" link (https://api.deepai.org/daily-time-sync/user/) next to
     the provider name, a notice banner, and help text inside the Add API Key
     modal. Best-effort: if the chunk anchors changed in a new 9Router build,
     this step is skipped with a warning and the core mount still applies.
  5. DB step (unless --skip-db): ensures the embedded DB account + gateway key
     and the 9Router provider node/connection exist. With --lane-key-file it
     seeds/rotates that account and registers the node; without it, it only
     verifies an existing installation (the normal post-update reinstall path,
     where ~/.9router data survived the update).

What an npm update of 9Router does and does not do:
  SURVIVES: ~/.9router/** (9Router DB incl. provider nodes/connections, the
  embedded DeepAI DB at ~/.9router/deepai/deepai.db, pricing cache, gateway
  key file), /etc/systemd/system/9router.service, this patcher repo.
  LOST (package dir is replaced): app/custom-server.js mount, app/deepai/
  bundle incl. lane-auth overlay, dashboard chunk UI link, and the separate
  Copilot Fusion chunk patch (re-run that patcher too). Re-running this
  script after an update restores everything above; accounts and gateway
  keys in ~/.9router keep working because they were never inside the package.

    # self reinstall after a 9Router update
    sudo systemctl stop 9router.service
    npm install -g 9router@latest
    python3 patch_deepai_embed.py
    sudo systemctl start 9router.service

    # fresh install on a friend's machine (9Router installed & started once)
    python3 patch_deepai_embed.py --username <label> --lane-key-file ~/deepai-code-key.txt
    # then restart 9Router and hard-refresh the dashboard (Ctrl+Shift+R)

Usage:
    python3 patch_deepai_embed.py [--check-only] [--force] [--skip-ui] [--skip-db]
        [--app-dir PATH] [--source PATH] [--prefix deepai] [--node-id ID]
        [--port 20128] [--username NAME] [--lane-key-file PATH]
"""
import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path

OLD_NODE_ID = "openai-compatible-chat-deepai-9router"
HERE = Path(__file__).resolve().parent


def log(msg):
    print(f"[deepai-patch] {msg}", flush=True)


def fail(msg):
    print(f"[deepai-patch] ERROR: {msg}", file=sys.stderr, flush=True)
    raise SystemExit(1)


def find_node():
    cands = sorted(Path.home().glob(".nvm/versions/node/*/bin/node"), reverse=True)
    if cands:
        return str(cands[0])
    return shutil.which("node") or "node"


def find_app_dir(explicit=None):
    if explicit:
        p = Path(explicit).expanduser()
        if (p / "custom-server.js").exists():
            return p
        fail(f"--app-dir {p} has no custom-server.js")
    env = os.environ.get("NINEROUTER_APP")
    cands = []
    if env:
        cands.append(Path(env).expanduser())
    try:
        root = subprocess.run(["npm", "root", "-g"], capture_output=True, text=True, timeout=30).stdout.strip()
        if root:
            cands.append(Path(root) / "9router" / "app")
    except Exception:
        pass
    cands += sorted(Path.home().glob(".nvm/versions/node/*/lib/node_modules/9router/app"),
                    key=lambda p: p.stat().st_mtime, reverse=True)
    cands += [Path("/usr/local/lib/node_modules/9router/app"),
              Path.home() / ".local/lib/node_modules/9router/app"]
    for p in cands:
        if (p / "custom-server.js").exists():
            return p
    fail("could not locate 9Router app dir (use --app-dir)")


def backup_once(path: Path):
    bak = path.with_name(path.name + ".pre-deepai.bak")
    if not bak.exists() and path.exists():
        shutil.copy2(path, bak)
    return bak


def detect_version(app: Path) -> str:
    """Best-effort 9Router version for reporting (never a hard gate)."""
    for cand in [app / "package.json", app.parent / "package.json"]:
        try:
            data = json.loads(cand.read_text())
        except Exception:
            continue
        if data.get("name") == "9router" and data.get("version"):
            return str(data["version"])
        if data.get("version"):
            return str(data["version"])
    return "unknown"


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


# --------------------------------------------------------------------- bundle
def copy_bundle(app: Path, source: Path, force: bool, port: int):
    dest = app / "deepai"
    if (dest / "server.js").exists() and not force:
        log(f"bundle already present at {dest} (use --force to recopy)")
    else:
        if dest.exists():
            if dest.name != "deepai" or dest.parent != app:
                fail(f"refusing to replace unexpected path {dest}")
            shutil.rmtree(dest)
        dest.mkdir(parents=True, exist_ok=True)
        for name in ["server.js", "package.json"]:
            shutil.copy2(source / name, dest / name)
        for name in ["src", "public", "node_modules", "tools"]:
            if (source / name).exists():
                shutil.copytree(source / name, dest / name)
        pkg = json.loads((dest / "package.json").read_text())
        pkg["name"] = "deepai-embedded"
        pkg["engines"] = {"node": ">=20.18.1"}
        (dest / "package.json").write_text(json.dumps(pkg, indent=2) + "\n")
        log(f"bundle copied: {source} -> {dest}")
    # lane-key-direct overlay (holds for both fresh and existing bundles)
    for rel in ["src/middleware/auth.js", "src/api/anthropic.js"]:
        srcf = HERE / "overlay/deepai" / rel
        dstf = dest / rel
        dstf.parent.mkdir(parents=True, exist_ok=True)
        if srcf.read_bytes() != dstf.read_bytes() if dstf.exists() else True:
            shutil.copy2(srcf, dstf)
            log(f"overlay applied: {rel}")
    # bundled tools pointers -> embedded DB / mount (cosmetic, best-effort)
    seed = dest / "tools/seed-account.py"
    if seed.exists():
        t = seed.read_text()
        t2 = t.replace("~/deepai-gateway/data/deepai.db", "~/.9router/deepai/deepai.db")
        if t2 != t:
            seed.write_text(t2)
    chk = dest / "tools/check.sh"
    if chk.exists():
        t = chk.read_text()
        t2 = t.replace("http://127.0.0.1:8787/v1/models", f"http://127.0.0.1:{port}/deepai/v1/models")
        if t2 != t:
            chk.write_text(t2)
    return dest


# -------------------------------------------------------------- custom-server
def patch_custom_server(app: Path, node):
    p = app / "custom-server.js"
    text = p.read_text()
    if "DeepAI embedded lane" in text:
        log("custom-server.js: mount already present, skipping")
        return True
    starter = (HERE / "blocks/starter.txt").read_text()
    dispatch = (HERE / "blocks/dispatch.txt").read_text()

    # --- starter insertion with fallbacks (version-flexible anchors) ---
    inserted = False
    a1 = "let backgroundRefreshStarted = false;\n"
    if text.count(a1) == 1:
        text = text.replace(a1, a1 + "\n" + starter, 1)
        inserted = True
    else:
        m = re.search(r"let backgroundRefreshStarted\s*=\s*false;\n", text)
        if m:
            text = text[:m.end()] + "\n" + starter + text[m.end():]
            inserted = True
        elif "function startBackgroundTokenRefreshFromCustomServer" in text:
            i = text.index("function startBackgroundTokenRefreshFromCustomServer")
            text = text[:i] + starter + "\n" + text[i:]
            inserted = True
        else:
            m = re.search(r"process\.env\.NINEROUTER_PEER_TOKEN\s*=.*?\n", text)
            if m:
                text = text[:m.end()] + "\n" + starter + text[m.end():]
                inserted = True
    if not inserted:
        fail("custom-server.js: no starter anchor found in any known form; refusing to patch")

    # --- dispatch insertion: the `return handler(req, res)` that follows the
    # x-9r-peer-token stamping inside the wrapped createServer handler ---
    i_tok = text.find('req.headers["x-9r-peer-token"] = PEER_TOKEN;')
    m = re.search(r"return handler\(req,\s*res\);", text[i_tok:] if i_tok >= 0 else text)
    if not m:
        fail("custom-server.js: dispatch anchor (return handler(req,res)) not found; refusing to patch")
    ins_at = (i_tok if i_tok >= 0 else 0) + m.start()
    text = text[:ins_at] + dispatch + text[ins_at:]

    # --- eager start on listening (best-effort; dispatch also starts lazily) ---
    m = re.search(r"(startBackgroundTokenRefreshFromCustomServer\(\);\n)([ \t]*\}\);)", text)
    if m:
        text = text[:m.end(1)] + "    startDeepaiEmbedded();\n" + text[m.end(1):]
    else:
        log("custom-server.js: listening anchor not found; embedded app will start lazily on first /deepai/* request")
    backup_once(p)
    p.write_text(text)
    r = run([node, "--check", str(p)])
    if r.returncode != 0:
        fail(f"custom-server.js syntax check failed:\n{r.stderr[:800]}")
    log("custom-server.js: /deepai mount installed (syntax OK)")
    return True


# ------------------------------------------------------------------ dashboard
def patch_chunk(app: Path, node, node_id: str):
    """Best-effort dashboard link patch (version-flexible, never fatal).

    Discovery is by content, not hashed filename: candidate page chunks are
    those containing the provider-object construction. Each sub-edit (modal
    help paragraph, provider notice spread) is applied only if its anchor is
    found in a known form; missing anchors warn and skip that sub-edit. A
    syntax failure restores the chunk and warns instead of aborting the
    whole install — the core /deepai mount does not depend on this UI link.
    """
    base = app / ".next-cli-build/static/chunks"
    if not base.exists():
        log("dashboard chunk: .next-cli-build not found, skipping UI link")
        return False
    modal = (HERE / "blocks/modal-paragraph.txt").read_text().replace(OLD_NODE_ID, node_id)
    if not modal.rstrip().endswith(","):
        modal = modal.rstrip() + ","
    # Modal condition via URL path instead of a minified variable name:
    # replace everything up to the first "&&" with a pathname test.
    if "&&" in modal:
        modal = f'window.location.pathname.includes("{node_id}")' + modal[modal.index("&&"):]
    spread_tpl = (HERE / "blocks/ty-spread.txt").read_text().replace(OLD_NODE_ID, node_id)
    xai = "Use a direct xAI API key from console.x.ai. This is separate from Grok Build OAuth."
    applied = False
    for cand in sorted(base.rglob("page-*.js")):
        try:
            t = cand.read_text(errors="ignore")
        except Exception:
            continue
        m_ty = re.search(r"(\w+)=(\w+)\?\{id:\2\.id,", t)
        if not m_ty:
            continue
        if "daily-time-sync/user/" in t:
            log(f"dashboard chunk {cand.name}: UI link already present, skipping")
            applied = True
            continue
        orig = t
        changed = False
        # modal paragraph after the xAI help paragraph (either sub-edit may skip)
        xi = t.find(xai)
        if xi >= 0:
            ins = t.find('"}),', xi)
            if ins >= 0:
                pos = ins + len('"}),')
                t = t[:pos] + modal + t[pos:]
                changed = True
            else:
                log(f"dashboard chunk {cand.name}: modal insert point missing, skipping modal help")
        else:
            log(f"dashboard chunk {cand.name}: xAI anchor missing, skipping modal help")
        # provider notice spread inside the synthetic provider object (detected var)
        wvar = m_ty.group(2)
        tm = re.search(rf"type:{re.escape(wvar)}\.type\}}", t[m_ty.start():m_ty.start() + 1200])
        if tm:
            spread = spread_tpl.replace("w.id", f"{wvar}.id")
            wend = m_ty.start() + tm.start()
            t = t[:wend] + f"type:{wvar}.type" + spread + t[wend + len(f"type:{wvar}.type}}"):]
            changed = True
        else:
            log(f"dashboard chunk {cand.name}: ty type anchor missing, skipping provider notice")
        if not changed:
            continue
        bak = backup_once(cand)
        cand.write_text(t)
        code = ("const fs=require('fs'),vm=require('vm');"
                "new vm.Script(fs.readFileSync(process.argv[1],'utf8'));console.log('ok')")
        r = run([node, "-e", code, str(cand)])
        if r.returncode != 0:
            shutil.copy2(bak, cand)
            log(f"dashboard chunk {cand.name}: syntax check failed, restored original "
                f"(UI link skipped for this version; core mount unaffected)")
            continue
        log(f"dashboard chunk {cand.name}: Get API Key link installed (backup {bak.name})")
        applied = True
    if not applied:
        log("dashboard chunk: no candidate chunk patched (UI link skipped; core mount unaffected)")
    return applied


# ------------------------------------------------------------------------- DB
def home9():
    return Path.home() / ".9router"


def embedded_db_path():
    return home9() / "deepai" / "deepai.db"


def init_embedded_db(deepai_dir: Path, node):
    dbp = embedded_db_path()
    dbp.parent.mkdir(parents=True, exist_ok=True)
    if dbp.exists():
        return dbp
    code = ("import {openDatabase} from './src/db.js';"
            f"const db=openDatabase({json.dumps(str(dbp))});db.close();console.log('init ok')")
    r = run([node, "--input-type=module", "-e", code], cwd=str(deepai_dir))
    if r.returncode != 0:
        fail(f"embedded DB init failed:\n{(r.stderr or r.stdout)[:800]}")
    log(f"embedded DB initialized: {dbp}")
    return dbp


def upsert_account(dbp: Path, username: str, lane: str):
    now = int(time.time() * 1000)
    lane_hash = hashlib.sha256(lane.encode()).hexdigest()
    con = sqlite3.connect(str(dbp), timeout=30)
    cur = con.cursor()
    row = cur.execute("SELECT id FROM accounts WHERE username=?", (username,)).fetchone()
    if row:
        cur.execute("UPDATE accounts SET api_key=?, updated_at=?, last_seen_at=? WHERE username=?",
                    (lane, now, now, username))
    else:
        cur.execute("INSERT INTO accounts (username, api_key, is_pro, created_at, updated_at, last_seen_at) "
                    "VALUES (?,?,0,?,?,?)", (username, lane, now, now, now))
    cur.execute("UPDATE api_keys SET owner_key_hash=? WHERE owner_username=?", (lane_hash, username))
    con.commit()
    con.close()
    return lane_hash


def ensure_gateway_key(dbp: Path, username: str, lane_hash: str, prefix: str):
    keyfile = home9() / "deepai-gateway-key.txt"
    plain = keyfile.read_text().strip() if keyfile.exists() else ""
    now = int(time.time() * 1000)

    def row_for(p):
        con = sqlite3.connect(str(dbp))
        r = con.execute("SELECT owner_username FROM api_keys WHERE key_hash=?",
                        (hashlib.sha256(p.encode()).hexdigest(),)).fetchone()
        con.close()
        return r

    row = row_for(plain) if plain else None
    if plain and row and row[0] == username:
        return plain
    if not plain or (row and row[0] != username):
        plain = "sk-" + secrets.token_hex(20)
        fd = os.open(str(keyfile), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(plain + "\n")
        os.chmod(keyfile, 0o600)
    con = sqlite3.connect(str(dbp), timeout=30)
    con.execute("INSERT INTO api_keys (id,name,prefix,key_hash,created_at,limit_window,allowed_models,"
                "model_category,owner_username,owner_key_hash,models_restricted) "
                "VALUES (?,?,?,?,?,'unlimited','[]','all',?,?,0)",
                ("key_" + str(uuid.uuid4()), f"9router-{prefix}", plain[:11],
                 hashlib.sha256(plain.encode()).hexdigest(), now, username, lane_hash))
    con.commit()
    con.close()
    log(f"gateway key registered for owner {username} (plaintext in {keyfile}, mode 0600)")
    return plain


def register_node(prefix: str, node_id: str, port: int, gateway_plain):
    db = home9() / "db" / "data.sqlite"
    if not db.exists():
        log(f"9Router DB not found at {db}, skipping node registration "
            "(start 9Router once, then re-run this patcher)")
        return
    base = f"http://127.0.0.1:{port}/deepai/v1"
    iso = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    node_data = json.dumps({"prefix": prefix, "apiType": "chat", "baseUrl": base})
    con = sqlite3.connect(str(db), timeout=30)
    cur = con.cursor()
    cols = [r[1] for r in cur.execute("PRAGMA table_info(providerNodes)")]
    has_times = "createdAt" in cols
    if cur.execute("SELECT id FROM providerNodes WHERE id=?", (node_id,)).fetchone():
        if has_times:
            cur.execute("UPDATE providerNodes SET data=?, updatedAt=? WHERE id=?", (node_data, iso, node_id))
        else:
            cur.execute("UPDATE providerNodes SET data=? WHERE id=?", (node_data, node_id))
        log(f"provider node {node_id} -> {base}")
    else:
        if has_times:
            cur.execute("INSERT INTO providerNodes (id,type,name,data,createdAt,updatedAt) VALUES (?,?,?,?,?,?)",
                        (node_id, "openai-compatible", prefix, node_data, iso, iso))
        else:
            cur.execute("INSERT INTO providerNodes (id,type,name,data) VALUES (?,?,?,?)",
                        (node_id, "openai-compatible", prefix, node_data))
        log(f"provider node created {node_id} -> {base}")
    psd = {"prefix": prefix, "apiType": "chat", "baseUrl": base, "nodeName": prefix,
           "connectionProxyEnabled": False, "connectionProxyUrl": "", "connectionNoProxy": ""}
    crow = cur.execute("SELECT id, data FROM providerConnections WHERE provider=? ORDER BY priority LIMIT 1",
                       (node_id,)).fetchone()
    if crow:
        data = json.loads(crow[1] or "{}")
        data["apiKey"] = gateway_plain
        cur_psd = dict(data.get("providerSpecificData") or {})
        cur_psd.update(psd)
        data["providerSpecificData"] = cur_psd
        if has_times:
            cur.execute("UPDATE providerConnections SET data=?, updatedAt=? WHERE id=?",
                        (json.dumps(data), iso, crow[0]))
        else:
            cur.execute("UPDATE providerConnections SET data=? WHERE id=?", (json.dumps(data), crow[0]))
        log("existing connection credential refreshed (gateway key)")
    else:
        data = {"apiKey": gateway_plain, "providerSpecificData": psd, "testStatus": "unknown"}
        ccols = [r[1] for r in cur.execute("PRAGMA table_info(providerConnections)")]
        vals = {"id": str(uuid.uuid4()), "provider": node_id, "authType": "apikey",
                "name": f"{prefix}-gateway", "email": None,
                "priority": 1 if "priority" in ccols else None, "isActive": 1 if "isActive" in ccols else None,
                "data": json.dumps(data)}
        if "createdAt" in ccols:
            vals["createdAt"] = iso
        if "updatedAt" in ccols:
            vals["updatedAt"] = iso
        insert_cols = [c for c in vals if c in ccols]
        cur.execute(f"INSERT INTO providerConnections ({','.join(insert_cols)}) VALUES ({','.join('?' * len(insert_cols))})",
                    [vals[c] for c in insert_cols])
        log(f"provider connection created for {node_id} (gateway key in ~/.9router/deepai-gateway-key.txt)")
    con.commit()
    con.close()


def db_report(prefix: str, node_id: str) -> bool:
    ok = True
    dbp = embedded_db_path()
    if dbp.exists():
        con = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True)
        try:
            n = con.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
            users = [r[0] for r in con.execute("SELECT username FROM accounts ORDER BY id")]
            log(f"embedded DB: accounts={n} users={users}")
        except Exception as e:
            log(f"embedded DB: unreadable ({e})")
            ok = False
        con.close()
    else:
        log("embedded DB: not created yet (expected on a fresh install before seeding)")
        ok = False
    gdb = home9() / "db" / "data.sqlite"
    if gdb.exists():
        con = sqlite3.connect(f"file:{gdb}?mode=ro", uri=True)
        r = con.execute("SELECT data FROM providerNodes WHERE id=?", (node_id,)).fetchone()
        if r:
            base = json.loads(r[0]).get("baseUrl", "")
            good = base.endswith("/deepai/v1")
            log(f"9Router node {node_id}: baseUrl={base} ({'internal mount OK' if good else 'NOT internal mount'})")
            ok = ok and good
        else:
            log(f"9Router node {node_id}: missing")
            ok = False
        con.close()
    else:
        log("9Router DB: not found (9Router not initialized yet)")
        ok = False
    return ok


# ------------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(description="Install/reinstall the embedded DeepAI lane into 9Router.")
    ap.add_argument("--app-dir", default=None, help="9Router app dir (auto-detected by default)")
    ap.add_argument("--source", default=str(Path.home() / "deepai-gateway"),
                    help="deepai-gateway source checkout to copy the bundle from")
    ap.add_argument("--prefix", default="deepai", help="provider prefix / node name (default deepai)")
    ap.add_argument("--node-id", default=None, help="provider node id (default openai-compatible-chat-<prefix>-9router)")
    ap.add_argument("--port", type=int, default=20128, help="9Router port embedded mount lives on")
    ap.add_argument("--username", default=None, help="DeepAI account label for seeding (default: user-<hash8> of lane key)")
    ap.add_argument("--lane-key-file", default=None, help="0600 file containing only the DeepAI lane key (seeds/rotates account)")
    ap.add_argument("--force", action="store_true", help="recopy the whole bundle even if present")
    ap.add_argument("--skip-ui", action="store_true", help="skip dashboard chunk link patch")
    ap.add_argument("--skip-db", action="store_true", help="skip embedded/9Router DB steps")
    ap.add_argument("--check-only", action="store_true", help="report state only, write nothing")
    args = ap.parse_args()

    node_id = args.node_id or f"openai-compatible-chat-{args.prefix}-9router"
    app = find_app_dir(args.app_dir)
    node = find_node()
    log(f"9Router app dir: {app}")
    log(f"9Router version detected: {detect_version(app)} (no hard version gate)")
    log(f"node id: {node_id} | prefix: {args.prefix} | port: {args.port}")

    if args.check_only:
        ok = True
        bd = app / "deepai"
        has_bundle = (bd / "server.js").exists()
        log(f"bundle present: {has_bundle} ({bd})")
        ok = ok and has_bundle
        if has_bundle:
            for rel in ["src/middleware/auth.js", "src/api/anthropic.js"]:
                same = (bd / rel).read_bytes() == (HERE / "overlay/deepai" / rel).read_bytes() \
                    if (bd / rel).exists() else False
                log(f"overlay {rel}: {'applied' if same else 'DIFFERS/missing'}")
                ok = ok and same
        cs = (app / "custom-server.js").read_text(errors="ignore")
        mounted = "DeepAI embedded lane" in cs
        log(f"custom-server mount: {'present' if mounted else 'MISSING'}")
        ok = ok and mounted
        chunk_ok = False
        base = app / ".next-cli-build/static/chunks"
        if base.exists():
            for cand in base.rglob("page-*.js"):
                t = cand.read_text(errors="ignore")
                if re.search(r"\w+=\w+\?\{id:\w+\.id,", t) or "daily-time-sync/user/" in t:
                    chunk_ok = "daily-time-sync/user/" in t
                    log(f"dashboard chunk {cand.name}: UI link {'present' if chunk_ok else 'MISSING'}")
                    break
        ok = ok and chunk_ok
        if not args.skip_db:
            ok = db_report(args.prefix, node_id) and ok
        print("[deepai-patch] CHECK:", "ALL APPLIED" if ok else "NOT FULLY APPLIED (run without --check-only)")
        return 0 if ok else 1

    source = Path(args.source).expanduser()
    if not (source / "server.js").exists():
        fail(f"source bundle not found at {source} (clone lavabyte/deepai-gateway there, or pass --source)")
    deepai_dir = copy_bundle(app, source, args.force, args.port)
    patch_custom_server(app, node)
    if not args.skip_ui:
        patch_chunk(app, node, node_id)
    if not args.skip_db:
        if args.lane_key_file:
            lane = Path(args.lane_key_file).expanduser().read_text().strip()
            if len(lane) < 8:
                fail("lane key file empty/too short")
            username = args.username or ("user-" + hashlib.sha256(lane.encode()).hexdigest()[:8])
            dbp = init_embedded_db(deepai_dir, node)
            lane_hash = upsert_account(dbp, username, lane)
            gateway = ensure_gateway_key(dbp, username, lane_hash, args.prefix)
            register_node(args.prefix, node_id, args.port, gateway)
            log(f"account seeded: {username}")
        else:
            db_report(args.prefix, node_id)
            log("no --lane-key-file given: DB left as-is (normal post-update reinstall). "
                "Pass --lane-key-file + --username to seed/rotate an account or register on a fresh install.")
    # verification probes (non-fatal reporting)
    r = run([node, "--input-type=module", "-e", "import('./server.js').then(m=>console.log(Object.keys(m).join(',')))"],
            cwd=str(deepai_dir))
    log(f"bundle import probe rc={r.returncode} out={(r.stdout or '').strip()[:120]}")
    print("[deepai-patch] DONE. Next: restart 9Router, e.g.")
    print("  sudo systemctl restart 9router.service   # or: sudo systemctl start 9router.service")
    print("  curl -s http://127.0.0.1:%d/deepai/healthz" % args.port)
    print("Then hard-refresh the dashboard provider page (Ctrl+Shift+R; chunk cache is immutable).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
