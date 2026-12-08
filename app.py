"""IP Phone Document Management System - runs locally on your computer."""
import io, json, os, re, secrets, subprocess, sys, threading, webbrowser, datetime as dt
from flask import Flask, request, jsonify, session, send_file, abort
from werkzeug.security import generate_password_hash, check_password_hash
from dms import db, analyze, extract, ingest

HOST = os.environ.get("DMS_HOST", "127.0.0.1")
PORT = int(os.environ.get("DMS_PORT", "8765"))

db.init()
app = Flask(__name__, static_folder="static", static_url_path="/static")

def setting(key, value=None):
    c = db.connect()
    try:
        if value is not None:
            with c:
                c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, value))
        r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return r[0] if r else None
    finally:
        c.close()

app.secret_key = setting("secret") or setting("secret", secrets.token_hex(32))
app.config.update(SESSION_COOKIE_SAMESITE="Strict", SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_NAME="ipdms", MAX_CONTENT_LENGTH=2 * 1024 ** 3)

@app.before_request
def guard():
    host = request.host.rsplit(":", 1)[0]
    if HOST == "127.0.0.1" and host not in ("127.0.0.1", "localhost"):
        abort(403)
    if request.method not in ("GET", "HEAD") and request.headers.get("X-DMS") != "1":
        abort(403)
    if request.path.startswith("/api/") and request.path not in ("/api/auth",) and not session.get("ok"):
        abort(401)

@app.after_request
def headers(r):
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["X-Frame-Options"] = "SAMEORIGIN"
    r.headers["Cache-Control"] = "no-store"
    r.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'self'; frame-src 'self'"
    return r

@app.get("/")
def index():
    return app.send_static_file("index.html")

@app.route("/api/auth", methods=["GET", "POST"])
def auth():
    stored = setting("password")
    if request.method == "GET":
        return jsonify(configured=bool(stored), ok=bool(session.get("ok")))
    pw = (request.json or {}).get("password", "")
    if not stored:
        if request.remote_addr != "127.0.0.1":
            return jsonify(error="Set the first password on the computer running the system."), 403
        if len(pw) < 6:
            return jsonify(error="Use at least 6 characters."), 400
        setting("password", generate_password_hash(pw))
    elif not check_password_hash(stored, pw):
        threading.Event().wait(1)
        return jsonify(error="Wrong password."), 403
    session["ok"] = True
    return jsonify(ok=True)

@app.post("/api/logout")
def logout():
    session.clear()
    return jsonify(ok=True)

def valid_year(v):
    if v in (None, "", "all", "auto"):
        return None
    try:
        y = int(v)
    except (TypeError, ValueError):
        abort(400, "Year must be a number")
    if not 1990 <= y <= 2199:
        abort(400, "Year out of range")
    return y

def q(sql, args=()):
    c = db.connect()
    try:
        return [dict(r) for r in c.execute(sql, args)]
    finally:
        c.close()

# ---------- years ----------
@app.get("/api/years")
def years():
    return jsonify(years=q("""SELECT y.year,
        (SELECT COUNT(*) FROM records r WHERE r.year=y.year) records,
        (SELECT COUNT(*) FROM files f WHERE f.year=y.year AND f.status<>'skipped') documents
        FROM (SELECT year, MAX(added_manually) m FROM years GROUP BY year) y
        WHERE y.m=1 OR records>0 OR documents>0 ORDER BY y.year"""),
        unassigned=q("SELECT COUNT(*) n FROM records WHERE year IS NULL")[0]["n"],
        categories=analyze.CATEGORIES)

@app.post("/api/years")
def add_year():
    y = valid_year(request.json.get("year"))
    if not y:
        abort(400, "Enter a year")
    c = db.connect()
    with c:
        c.execute("INSERT INTO years VALUES(?,1) ON CONFLICT(year) DO UPDATE SET added_manually=1", (y,))
    c.close()
    return jsonify(ok=True)

# ---------- uploads ----------
@app.post("/api/uploads")
def create_upload():
    d = request.json
    return jsonify(id=ingest.new_upload("browser", d.get("label") or "Upload", valid_year(d.get("year"))))

@app.post("/api/uploads/<int:uid>/files")
def upload_files(uid):
    if not q("SELECT 1 x FROM uploads WHERE id=?", (uid,)):
        abort(404)
    files, paths = request.files.getlist("files"), request.form.getlist("paths")
    c = db.connect()
    failed = []
    for f, p in zip(files, paths):
        try:
            with c:
                ingest.add_file(c, uid, p, iter(lambda: f.stream.read(1 << 20), b""))
        except OSError as e:
            failed.append(f"{p}: {e}")
    c.close()
    ingest.wake.set()
    return jsonify(ok=True, failed=failed)

@app.post("/api/uploads/<int:uid>/finish")
def finish_upload(uid):
    c = db.connect()
    with c:
        c.execute("UPDATE uploads SET receiving=0 WHERE id=?", (uid,))
    c.close()
    return jsonify(ok=True)

@app.post("/api/import-folder")
def import_folder():
    if request.remote_addr != "127.0.0.1":
        abort(403, "Folder import is only available on the computer running the system")
    d = request.json
    path = (d.get("path") or "").strip().strip('"')
    if not os.path.isdir(path):
        return jsonify(error="Folder not found. Paste the full path, e.g. D:\\IP Phone Data 2025"), 400
    uid = ingest.new_upload("folder", path, valid_year(d.get("year")))
    threading.Thread(target=ingest.import_folder, args=(uid, path), daemon=True).start()
    return jsonify(id=uid)

@app.get("/api/uploads")
def uploads():
    return jsonify(q("""SELECT u.*, COUNT(f.id) total,
        COALESCE(SUM(f.status='queued'),0) pending, COALESCE(SUM(f.status='ok'),0) ok,
        COALESCE(SUM(f.status='partial'),0) partial, COALESCE(SUM(f.status='error'),0) errors,
        COALESCE(SUM(f.status='stored'),0) stored, COALESCE(SUM(f.status='skipped'),0) skipped,
        COALESCE(SUM(f.duplicate_of IS NOT NULL),0) duplicates
        FROM uploads u LEFT JOIN files f ON f.upload_id=u.id GROUP BY u.id ORDER BY u.id DESC"""))

@app.post("/api/files/<int:fid>/retry")
def retry(fid):
    c = db.connect()
    with c:
        if not c.execute("SELECT 1 FROM files WHERE id=? AND status='error'", (fid,)).fetchone():
            abort(400)
        c.execute("UPDATE files SET status='queued', message='' WHERE id=?", (fid,))
    c.close()
    ingest.wake.set()
    return jsonify(ok=True)

# ---------- search ----------
TEXT_FILTERS = ["employee", "extension", "serial", "ip", "mac", "department", "location", "model", "asset", "vendor"]

def like(s):
    return "%" + s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"

def term_sql(column, term):
    alts = [term.casefold()]
    c = analyze.compact(term)
    if re.fullmatch(r"(sep)?[0-9a-f]{2}([:.\- ]?[0-9a-f]{2}){3,}", term.casefold()):
        alts.append(analyze.mac_key(c))
    return "(" + " OR ".join([f"{column} LIKE ? ESCAPE '\\'"] * len(alts)) + ")", [like(a) for a in alts]

def terms_of(text):
    return [a or b for a, b in re.findall(r'"([^"]+)"|(\S+)', text or "")]

def where(a):
    w, p = ["1=1"], []
    year = a.get("year")
    if year == "none":
        w.append("r.year IS NULL")
    elif valid_year(year):
        w.append("r.year=?"); p.append(valid_year(year))
    terms = terms_of(a.get("q"))
    if terms:
        parts = []
        for t in terms:
            s, x = term_sql("r.search", t)
            parts.append(s); p += x
        w.append("(" + (" OR " if a.get("mode") == "any" else " AND ").join(parts) + ")")
    for f in TEXT_FILTERS:
        v = (a.get(f) or "").strip()
        if not v:
            continue
        if f in ("mac", "serial"):
            w.append(f"REPLACE(REPLACE(REPLACE(REPLACE(LOWER(r.{f}),':',''),'-',''),'.',''),' ','') LIKE ?")
            p.append(like(analyze.compact(v)))
        else:
            w.append(f"r.{f} LIKE ? ESCAPE '\\'"); p.append(like(v))
    if a.get("category"):
        w.append("EXISTS(SELECT 1 FROM record_categories rc WHERE rc.record_id=r.id AND rc.category=?)"); p.append(a["category"])
    if a.get("status"):
        w.append("r.status_group=?"); p.append(a["status"])
    # date filter: record date
    if a.get("date_from"):
        w.append("r.record_date GLOB '????-??-??' AND r.record_date>=?"); p.append(a["date_from"])
    if a.get("date_to"):
        w.append("r.record_date GLOB '????-??-??' AND r.record_date<=?"); p.append(a["date_to"])
    wr = a.get("warranty")
    if wr:
        today = dt.date.today()
        iso = "r.warranty_end GLOB '????-??-??'"
        if wr == "expired":
            w.append(f"{iso} AND r.warranty_end<?"); p.append(today.isoformat())
        elif wr == "expiring":
            w.append(f"{iso} AND r.warranty_end BETWEEN ? AND ?"); p += [today.isoformat(), (today + dt.timedelta(90)).isoformat()]
        elif wr == "valid":
            w.append(f"{iso} AND r.warranty_end>=?"); p.append(today.isoformat())
        elif wr == "unknown":
            w.append(f"(r.warranty_end IS NULL OR NOT {iso})")
    return " AND ".join(w), p

SELECT = """SELECT r.*, f.name file_name, f.folder, f.rel_path, f.source_path, f.ext,
  (SELECT GROUP_CONCAT(category,'; ') FROM record_categories rc WHERE rc.record_id=r.id) categories
  FROM records r JOIN files f ON f.id=r.file_id"""

def public(r, terms=()):
    r["raw"] = json.loads(r["raw"] or "[]")
    blob = r.pop("search", "") or ""
    r.pop("fingerprint", None)
    r["snippet"] = ""
    if r["kind"] == "document":
        for t in terms:
            i = blob.find(t.casefold())
            if i >= 0:
                r["snippet"] = " ".join(blob[max(0, i - 80):i + 160].split())
                break
    return r

@app.get("/api/search")
def search():
    w, p = where(request.args)
    page = max(1, request.args.get("page", 1, type=int))
    total = q(f"SELECT COUNT(*) n FROM records r WHERE {w}", p)[0]["n"]
    rows = q(f"{SELECT} WHERE {w} ORDER BY r.year DESC, r.file_id, r.id LIMIT 50 OFFSET ?", p + [(page - 1) * 50])
    terms = terms_of(request.args.get("q"))
    # documents whose full text / name / folder matches (covers titles and notes outside table rows)
    docs = []
    structured = any(request.args.get(k) for k in TEXT_FILTERS + ["category", "status", "warranty", "date_from", "date_to"])
    if terms and not structured:
        dw, dp = [], []
        for t in terms:
            s, x = term_sql("search", t)
            dw.append(s); dp += x
        sql = "SELECT id,name,folder,year,status,ext FROM files WHERE (" + (" OR " if request.args.get("mode") == "any" else " AND ").join(dw) + ")"
        y = request.args.get("year")
        if y == "none":
            sql += " AND year IS NULL"
        elif valid_year(y):
            sql += " AND (year=? OR id IN (SELECT file_id FROM records WHERE year=?))"
            dp += [valid_year(y)] * 2
        docs = q(sql + " ORDER BY id DESC LIMIT 200", dp)
    return jsonify(total=total, page=page, records=[public(r, terms) for r in rows], documents=docs)

def safe_cell(ws, row, col, v):
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    if isinstance(v, str):
        v = ILLEGAL_CHARACTERS_RE.sub("", v)[:32000]
    c = ws.cell(row=row, column=col, value=v)
    if isinstance(v, str):
        c.data_type = "s"  # never let document text run as a formula
    return c

@app.get("/api/export")
def export():
    import openpyxl
    from openpyxl.styles import Font, PatternFill
    w, p = where(request.args)
    rows = q(f"{SELECT} WHERE {w} ORDER BY r.year, r.file_id, r.id LIMIT 200000", p)
    cols = ["year", *db.FIELDS, "categories", "file_name", "folder", "sheet", "row_num"]
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Search results"
    for i, n in enumerate(cols + ["all original values"], 1):
        c = safe_cell(ws, 1, i, n.replace("_", " ").title())
        c.font, c.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F3A5F")
        ws.column_dimensions[c.column_letter].width = 18
    for ri, r in enumerate(rows, 2):
        for i, n in enumerate(cols, 1):
            safe_cell(ws, ri, i, r[n])
        safe_cell(ws, ri, len(cols) + 1, " | ".join(f"{k}: {v}" for k, v in json.loads(r["raw"] or "[]")))
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return send_file(out, as_attachment=True, download_name=f"ip-phone-results-{dt.date.today()}.xlsx")

# ---------- dashboard ----------
def devices(rows):
    """Group records into physical phones by serial number and MAC address."""
    parent = {}
    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    keyed = []
    for r in rows:
        s, m = analyze.id_key(r["serial"]), analyze.id_key(analyze.mac_key(r["mac"]))
        keys = ([("s", s)] if s else []) + ([("m", m)] if m else [])
        if not keys:
            continue
        for k in keys[1:]:
            parent[find(k)] = find(keys[0])
        keyed.append((keys[0], r))
    out = {}
    for k, r in keyed:
        out.setdefault(find(k), []).append(r)
    return list(out.values())

def latest(history, field):
    """Most recent non-blank value, ordered by year, record date, then upload order."""
    have = [r for r in history if r[field]]
    if not have:
        return None
    return max(have, key=lambda r: (r["year"] or 0, r["record_date"] if re.match(r"\d{4}-", r["record_date"] or "") else "", r["id"]))[field]

def stats(year):
    cond, p = ("year=?", [year]) if year else ("1=1", [])
    rcond = "r.year=?" if year else "1=1"
    rows = q(f"SELECT id,year,serial,mac,status_group,warranty_end,record_date,department,location,model FROM records WHERE {cond}", p)
    dev = devices(rows)
    today = dt.date.today().isoformat()
    state = [{f: latest(h, f) for f in ("status_group", "warranty_end", "department", "location", "model")} for h in dev]
    def breakdown(field):
        n = {}
        for s in state:
            k = s[field] or "Not recorded"
            n[k] = n.get(k, 0) + 1
        return sorted(n.items(), key=lambda x: -x[1])[:10]
    def cat_count(cat):
        return q(f"SELECT COUNT(DISTINCT r.fingerprint || ':' || r.kind || CASE WHEN r.kind='document' THEN f.sha256 ELSE '' END) n FROM records r JOIN files f ON f.id=r.file_id JOIN record_categories c ON c.record_id=r.id WHERE c.category=? AND {rcond}", [cat] + p)[0]["n"]
    docs = q("SELECT COUNT(*) n FROM files WHERE status<>'skipped'" + (" AND (year=? OR id IN (SELECT file_id FROM records WHERE year=?))" if year else ""), p * 2)[0]["n"]
    iso = re.compile(r"\d{4}-\d\d-\d\d$")
    return dict(
        phones=len(dev), records=len(rows), documents=docs,
        active=sum(s["status_group"] == "Active" for s in state),
        faulty=sum(s["status_group"] == "Faulty" for s in state),
        repair=sum(s["status_group"] == "Under Repair" for s in state),
        no_status=sum(not s["status_group"] for s in state),
        expired=sum(bool(iso.match(s["warranty_end"] or "")) and s["warranty_end"] < today for s in state),
        no_warranty=sum(not iso.match(s["warranty_end"] or "") for s in state),
        replacements=cat_count("Replacement Records"),
        by_department=breakdown("department"), by_location=breakdown("location"),
        by_model=breakdown("model"), by_status=breakdown("status_group"),
        categories=[(r["category"], r["n"]) for r in q(f"SELECT c.category, COUNT(*) n FROM record_categories c JOIN records r ON r.id=c.record_id WHERE {rcond} GROUP BY c.category ORDER BY n DESC", p)])

@app.get("/api/stats")
def api_stats():
    d = stats(valid_year(request.args.get("year")))
    d["per_year"] = q("SELECT year, COUNT(*) n FROM records WHERE year IS NOT NULL GROUP BY year ORDER BY year")
    d["attention"] = q("SELECT COUNT(*) n FROM files WHERE status IN ('error','partial')")[0]["n"]
    return jsonify(d)

@app.get("/api/compare")
def compare():
    a, b = valid_year(request.args.get("a")), valid_year(request.args.get("b"))
    if not a or not b:
        abort(400, "Choose two years")
    def phones(y):
        out = {}
        for h in devices(q("SELECT * FROM records WHERE year=?", (y,))):
            info = {f: latest(h, f) for f in ("serial", "mac", "model", "employee", "department", "location", "status")}
            keys = {("s", analyze.id_key(r["serial"])) for r in h} | {("m", analyze.id_key(analyze.mac_key(r["mac"]))) for r in h}
            out[frozenset(k for k in keys if k[1])] = info
        return out
    pa, pb = phones(a), phones(b)
    index = {k: keys for keys in pb for k in keys}
    only_a, changed, matched = [], [], set()
    for keys, info in pa.items():
        other = next((index[k] for k in keys if k in index), None)
        if other is None:
            only_a.append(info)
            continue
        matched.add(other)
        diff = {f: [info[f], pb[other][f]] for f in ("employee", "department", "location", "status")
                if info[f] and pb[other][f] and info[f].casefold() != pb[other][f].casefold()}
        if diff:
            changed.append({"serial": info["serial"] or pb[other]["serial"], "mac": info["mac"] or pb[other]["mac"], "changes": diff})
    only_b = [v for k, v in pb.items() if k not in matched]
    return jsonify(a=stats(a), b=stats(b), only_a=only_a[:1000], only_b=only_b[:1000], changed=changed[:1000],
                   counts=dict(only_a=len(only_a), only_b=len(only_b), changed=len(changed), both=len(matched)))

# ---------- duplicates ----------
@app.get("/api/duplicates")
def duplicates():
    files = q("""SELECT f.id,f.name,f.folder,f.status, o.id original_id,o.name original_name,o.folder original_folder
                 FROM files f JOIN files o ON o.id=f.duplicate_of WHERE f.status<>'skipped' ORDER BY f.id DESC LIMIT 500""")
    rows = []
    for g in q("""SELECT fingerprint, COUNT(*) n FROM records WHERE kind='row' AND (serial IS NOT NULL OR mac IS NOT NULL OR extension IS NOT NULL OR asset IS NOT NULL)
                  GROUP BY fingerprint HAVING n>1 ORDER BY n DESC LIMIT 300"""):
        rows.append([public(r) for r in q(f"{SELECT} WHERE r.fingerprint=? AND r.kind='row' LIMIT 20", (g["fingerprint"],))])
    conflicts = []
    recs = q("SELECT year,serial,mac,ip,asset,extension FROM records")
    for label, key, other in (("Serial number with different MAC addresses", "serial", "mac"),
                              ("MAC address with different serial numbers", "mac", "serial"),
                              ("Asset number on different serial numbers", "asset", "serial"),
                              ("IP address on different phones (same year)", "ip", "serial"),
                              ("Extension on different phones (same year)", "extension", "serial")):
        groups = {}
        for r in recs:
            kv = analyze.compact(r[key]) if key != "ip" else (r[key] or "")
            ov = analyze.mac_key(r[other])
            if kv and analyze.id_key(ov) and (key not in ("serial", "mac", "asset") or analyze.id_key(kv)):
                gk = (kv, r["year"] if key in ("ip", "extension") else None)
                groups.setdefault(gk, {}).setdefault(ov, (r[key], r[other]))
        for (kv, y), vals in groups.items():
            if len(vals) > 1:
                conflicts.append(dict(type=label, field=key, value=next(iter(vals.values()))[0], year=y,
                                      others=[v[1] for v in vals.values()]))
    return jsonify(files=files, rows=rows, conflicts=conflicts[:500])

# ---------- documents ----------
@app.get("/api/files")
def files():
    w, p = ["1=1"], []
    y = request.args.get("year")
    if y == "none":
        w.append("year IS NULL")
    elif valid_year(y):
        w.append("(year=? OR id IN (SELECT file_id FROM records WHERE year=?))"); p += [valid_year(y)] * 2
    if request.args.get("upload", type=int):
        w.append("upload_id=?"); p.append(request.args.get("upload", type=int))
    if request.args.get("status"):
        w.append("status IN (%s)" % ",".join("?" * len(request.args["status"].split(",")))); p += request.args["status"].split(",")
    if request.args.get("q"):
        for t in terms_of(request.args["q"]):
            w.append("rel_path LIKE ? ESCAPE '\\'"); p.append(like(t))
    return jsonify(q(f"SELECT id,upload_id,name,folder,rel_path,ext,size,status,message,year,year_source,duplicate_of,uploaded_at FROM files WHERE {' AND '.join(w)} ORDER BY folder,name LIMIT 5000", p))

def get_file(fid):
    r = q("SELECT * FROM files WHERE id=?", (fid,))
    if not r or not r[0]["stored_path"]:
        abort(404)
    return r[0], db.DATA / r[0]["stored_path"]

@app.get("/api/files/<int:fid>")
def file_info(fid):
    f, _ = get_file(fid)
    f.pop("text"); f.pop("search")
    f["stored_full"] = str((db.DATA / f["stored_path"]).resolve())
    f["source_exists"] = bool(f["source_path"] and os.path.exists(f["source_path"]))
    f["categories"] = [r["category"] for r in q("SELECT DISTINCT c.category FROM record_categories c JOIN records r ON r.id=c.record_id WHERE r.file_id=?", (fid,))]
    f["record_count"] = q("SELECT COUNT(*) n FROM records WHERE file_id=?", (fid,))[0]["n"]
    return jsonify(f)

@app.get("/api/files/<int:fid>/download")
def download(fid):
    f, path = get_file(fid)
    return send_file(path, as_attachment=True, download_name=f["name"])

@app.get("/api/files/<int:fid>/pdf")
def pdf(fid):
    f, path = get_file(fid)
    if f["ext"] != ".pdf":
        abort(404)
    return send_file(path, mimetype="application/pdf")

@app.get("/api/files/<int:fid>/preview")
def preview(fid):
    f, path = get_file(fid)
    if f["ext"] in (".xlsx", ".xlsm", ".xls", ".csv", ".tsv"):
        try:
            res = extract.extract(path)
        except Exception as e:
            return jsonify(error=f"Preview not possible: {e}")
        names = [n for n, _ in res.tables]
        sheet = request.args.get("sheet") or (names[0] if names else None)
        rows = dict(res.tables).get(sheet, [])
        target = request.args.get("row", type=int)
        pos = next((i for i, (n, _) in enumerate(rows) if n == target), 0)
        start = request.args.get("start", type=int)
        if start is None:
            start = max(0, pos - 50)
        return jsonify(kind="sheet", sheets=names, sheet=sheet, start=start, total=len(rows), rows=rows[start:start + 300])
    return jsonify(kind="pdf" if f["ext"] == ".pdf" else "text", text=f["text"][:300000], truncated=len(f["text"]) > 300000)

def launch(args):
    subprocess.Popen(args)

@app.post("/api/files/<int:fid>/open")
def open_local(fid):
    """Open with the desktop application, or show in the file manager (this computer only)."""
    if request.remote_addr != "127.0.0.1":
        abort(403, "Only available on the computer running the system. Use Download instead.")
    f, stored = get_file(fid)
    what = request.json.get("what")
    path = stored.resolve()
    if what == "source":
        if not (f["source_path"] and os.path.exists(f["source_path"])):
            return jsonify(error="The original location is not available (moved, or uploaded through the browser)."), 400
        path = os.path.abspath(f["source_path"])
    path = str(path)
    if what == "open" and f["ext"] not in extract.SUPPORTED | {".png", ".jpg", ".jpeg", ".pptx", ".ppt"}:
        return jsonify(error="This file type is not opened directly for safety. Use Download."), 400
    try:
        if what == "open":
            os.startfile(path) if os.name == "nt" else launch(["open" if sys.platform == "darwin" else "xdg-open", path])
        elif os.name == "nt":
            subprocess.Popen(f'explorer /select,"{path}"')
        elif sys.platform == "darwin":
            launch(["open", "-R", path])
        else:
            launch(["xdg-open", os.path.dirname(path)])
    except OSError as e:
        return jsonify(error=str(e)), 500
    return jsonify(ok=True)

# ---------- manual corrections ----------
def log_edit(c, target, tid, field, old, new):
    c.execute("INSERT INTO edits(target,target_id,field,old,new,at) VALUES(?,?,?,?,?,?)", (target, tid, field, old, new, ingest.now()))

@app.get("/api/records/<int:rid>")
def record(rid):
    r = q(f"{SELECT} WHERE r.id=?", (rid,))
    if not r:
        abort(404)
    out = public(r[0])
    out["history"] = q("SELECT field,old,new,at FROM edits WHERE target='record' AND target_id=? ORDER BY id DESC", (rid,))
    return jsonify(out)

@app.patch("/api/records/<int:rid>")
def edit_record(rid):
    d = request.json
    c = db.connect()
    with c:
        r = c.execute("SELECT * FROM records WHERE id=?", (rid,)).fetchone()
        if not r:
            abort(404)
        extra = []
        for k in db.FIELDS:
            if k in d:
                new = (d[k] or "").strip() or None
                if k in ("record_date", "warranty_start", "warranty_end") and new:
                    new = analyze.parse_date(new) or new
                if new != r[k]:
                    c.execute(f"UPDATE records SET {k}=?, edited=1 WHERE id=?", (new, rid))
                    log_edit(c, "record", rid, k, r[k], new)
                    if new:
                        extra += [new, analyze.compact(new)]
                    if k == "status":
                        c.execute("UPDATE records SET status_group=? WHERE id=?", (analyze.status_group(new), rid))
        if extra:
            c.execute("UPDATE records SET search=search || ? WHERE id=?", ("\n" + "\n".join(extra).casefold(), rid))
        if "year" in d:
            y = valid_year(d["year"])
            if y != r["year"]:
                c.execute("UPDATE records SET year=?, year_source='corrected by you', edited=1 WHERE id=?", (y, rid))
                log_edit(c, "record", rid, "year", r["year"], y)
                if y:
                    c.execute("INSERT OR IGNORE INTO years(year) VALUES(?)", (y,))
        if "categories" in d:
            old = sorted(x[0] for x in c.execute("SELECT category FROM record_categories WHERE record_id=?", (rid,)))
            new = sorted(set(d["categories"]) & set(analyze.CATEGORIES)) or ["Uncategorised"]
            if old != new:
                c.execute("DELETE FROM record_categories WHERE record_id=?", (rid,))
                c.executemany("INSERT INTO record_categories VALUES(?,?)", [(rid, x) for x in new])
                c.execute("UPDATE records SET edited=1 WHERE id=?", (rid,))
                log_edit(c, "record", rid, "categories", "; ".join(old), "; ".join(new))
    c.close()
    return jsonify(ok=True)

@app.patch("/api/files/<int:fid>")
def edit_file(fid):
    f, _ = get_file(fid)
    y = valid_year(request.json.get("year"))
    c = db.connect()
    with c:
        c.execute("UPDATE files SET year=?, year_source='corrected by you' WHERE id=?", (y, fid))
        c.execute("UPDATE records SET year=?, year_source='corrected by you' WHERE file_id=?", (y, fid))
        if y:
            c.execute("INSERT OR IGNORE INTO years(year) VALUES(?)", (y,))
        log_edit(c, "file", fid, "year", f["year"], y)
    c.close()
    return jsonify(ok=True)

@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
def err(e):
    return jsonify(error=e.description), e.code

if __name__ == "__main__":
    if "--reset-password" in sys.argv:
        c = db.connect()
        with c:
            c.execute("DELETE FROM settings WHERE key='password'")
        sys.exit("Password cleared. Start the system and create a new one.")
    import socket
    from waitress import serve
    with socket.socket() as probe:  # started twice: just open the browser
        if probe.connect_ex(("127.0.0.1", PORT)) == 0:
            webbrowser.open(f"http://127.0.0.1:{PORT}")
            sys.exit(0)
    ingest.start()
    url = f"http://127.0.0.1:{PORT}"
    print(f"\n  IP Phone Document System is running at {url}\n  Data folder: {db.DATA}\n  Keep this window open. Press Ctrl+C to stop.\n")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.5, webbrowser.open, [url]).start()
    serve(app, host=HOST, port=PORT, threads=8, max_request_body_size=2 * 1024 ** 3)
