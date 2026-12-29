"""CrystalFlow invite server. One process owns the calculation queue."""
from collections import deque
from contextlib import closing
from datetime import datetime
import fcntl
import os
from io import BytesIO
import re
import sqlite3
from threading import Lock
import time
from urllib.parse import urlsplit

import bleach
from flask import Flask, Response, abort, g, jsonify, request, send_file
import markdown
from werkzeug.exceptions import HTTPException

import access
from administration import management
import advisor
import archive_sync
import autopilot
import cmsg
import planner
import project_runs
import tutorial
from engine_bridge import ROOT, MODEL, read, materials, models, prescreen

app = Flask(__name__)
app.register_blueprint(management)
app.config.update(MAX_CONTENT_LENGTH=96000)
app.json.ensure_ascii = False
app.json.sort_keys = False
PORT = int(os.getenv("CRYSTALFLOW_PORT", "8766"))
DB = ROOT / "DATABASE/materials.sqlite3"
REGISTRY = MODEL / "registry/models.json"
READY = DB.is_file() and REGISTRY.is_file() and (MODEL / "bin").is_dir()
index_lock = Lock()
index_db = None
index_version = None


def project_root():
    return access.workspace(g.user["id"])


def public_db():
    db = sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def index():
    """Cache the narrow search view in RAM. The original database is always opened read-only."""
    global index_db, index_version
    version = (DB.stat().st_mtime_ns, DB.stat().st_size)
    if index_version != version:
        conn = sqlite3.connect(":memory:", check_same_thread=False, uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute("ATTACH DATABASE ? AS src", (DB.as_uri() + "?mode=ro",))
        conn.execute("""CREATE TABLE entries AS SELECT id, formula, mp_formula, mp_id, elements, natoms,
            sg_number, sg_symbol, crystal_system, match_status, mp_band_gap_ev,mp_hull_ev_atom
            FROM src.mp_screening ORDER BY id""")
        conn.execute("CREATE INDEX by_id ON entries(id)")
        conn.execute("CREATE INDEX by_mp ON entries(mp_id)")
        conn.execute("CREATE TABLE release AS SELECT version,dataset FROM src.mp_release")
        conn.execute("DETACH DATABASE src")
        if index_db:
            index_db.close()
        index_db, index_version = conn, version
    return index_db


def bundle_for(folder):
    report = folder / "统一筛选报告.md"
    if report.is_file():
        for rel in archive_sync.BUNDLE_LINK.findall(report.read_text()):
            file = (folder / rel).resolve()
            if file.is_relative_to(folder.resolve()) and file.is_file():
                return file


def project_files():
    result = {}
    if g.user["admin"]:
        with access.transaction() as db:
            result.update(archive_sync.library(db))
    for p in sorted(project_root().glob("work[0-9]*"), key=lambda x: int(x.name[4:]) if x.name[4:].isdigit() else 0):
        if not re.fullmatch(r"work[1-9]\d*", p.name) or not (p / "project.md").is_file():
            continue
        state = read(p / ".studio.json")
        if state["status"] != "complete":
            continue
        n, title = int(p.name[4:]), state["name"]
        rounds = sorted(p.glob("rounds/r*/round.md"), reverse=True)
        paths = [p / "统一筛选报告.md", p / "project.md", *rounds]
        files = []
        for f in paths:
            if not f.resolve().is_relative_to(p.resolve()):
                continue
            label = {"project": "项目任务书", "report": "筛选报告", "round": f.parent.name + " 轮次记录"}.get(f.stem)
            files.append(dict(id=str(f.relative_to(p)), name=label or f.stem.replace("_", " "),
                              date=datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d")))
        result[p.name] = dict(title=title, number=n, rounds=len(rounds), files=files,
                              bundle=bool(bundle_for(p)), updated=max(item["date"] for item in files))
    return result


def render_report(path):
    return render_markdown(path.read_text(encoding="utf-8"))


def render_markdown(source):
    # Local paths and embedded HTML are never served as active links.
    source = re.sub(r"!?\[([^\]]+)\]\((?!https?://)[^)]*\)", r"\1", source)
    html = markdown.markdown(source, extensions=["tables", "fenced_code", "sane_lists"])
    tags = ["h1", "h2", "h3", "h4", "p", "table", "th", "td", "tr", "thead", "tbody",
            "a", "ul", "ol", "li", "pre", "code", "strong", "em", "br", "hr", "blockquote", "sub", "sup"]
    html = bleach.clean(html, tags=tags, attributes=lambda tag, k, v: tag == "a" and k == "href"
                        and v.startswith(("https://", "http://")), protocols=["http", "https"], strip=True)
    return html.replace("<a href=", '<a target="_blank" rel="noreferrer" href=')


PUBLIC = {"home", "static", "summary", "registry", "search", "material", "tutorial_data",
          "sign_in", "admin_page", "identity"}
BROWSE = {"registry", "material", "search", "list_runs", "create_run", "inspect_run", "advance"}
rate_lock = Lock()
buckets = {}


def throttle(key, limit):
    now = time.monotonic()
    with rate_lock:
        if len(buckets) >= 4096:
            for stale in [k for k, q in buckets.items() if not q or q[-1] < now - 60]:
                del buckets[stale]
            if key not in buckets and len(buckets) >= 4096:
                abort(429)
        hits = buckets.setdefault(key, deque())
        while hits and hits[0] <= now - 60:
            hits.popleft()
        if len(hits) >= limit:
            abort(429)
        hits.append(now)


def current_origin():
    host = request.host.lower()
    if host in (f"127.0.0.1:{PORT}", f"localhost:{PORT}"):
        return "http://" + host
    origin = os.environ.get("CRYSTALFLOW_ORIGIN", "").rstrip("/")
    saved = access.STATE / "public-origin"
    if not origin and saved.is_file():
        origin = saved.read_text().strip()
    if not origin or origin != "https://" + host or not urlsplit(origin).hostname:
        abort(403)
    return origin


@app.before_request
def authorize():
    g.origin = current_origin()
    if not request.endpoint:
        abort(404)
    if request.endpoint == "static":
        return
    g.user = access.account(request.cookies.get(access.COOKIE))
    if request.endpoint not in PUBLIC and not g.user:
        abort(401)
    if request.endpoint in BROWSE and not READY:
        abort(503)
    # Only a loopback-only Cloudflare tunnel may supply a per-visitor address.
    client = request.remote_addr
    if g.origin.endswith(".trycloudflare.com"):
        client = request.headers.get("CF-Connecting-IP", client)
    if request.method == "POST":
        if not request.is_json or request.headers.get("Origin") != g.origin:
            abort(403)
        data = request.get_json()
        if not isinstance(data, dict):
            abort(400)
        if request.endpoint == "sign_in":
            throttle(("account", client), 12)
            throttle("all_logins", 60)
        elif request.endpoint != "sign_out":
            throttle(("actions", g.user["id"]), 24)
            if data.get("kind") == "auto" or data.get("action") in ("interpret", "message", "mp_plan"):
                throttle(("planning", g.user["id"]), 6)
    if request.endpoint in ("search", "material", "registry", "summary"):
        throttle(("browse", client), 90)


@app.after_request
def headers(response):
    response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                             "Referrer-Policy": "no-referrer",
                             "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                             "img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"})
    return response


@app.errorhandler(ValueError)
@app.errorhandler(KeyError)
@app.errorhandler(TypeError)
def invalid(error):
    return jsonify(error=str(error) if isinstance(error, ValueError) else "请核对输入字段、格式与单位。"), 400


@app.get("/")
def home():
    return app.send_static_file("index.html")


@app.get("/admin", strict_slashes=False)
def admin_page():
    return app.send_static_file("admin.html")


@app.get("/api/auth/me")
def identity():
    return jsonify(user=dict(name=g.user["name"], admin=bool(g.user["admin"])) if g.user else None)


@app.errorhandler(HTTPException)
def http_error(exc):
    messages = {400: "请核对输入格式。", 401: "请使用受邀账号登录。", 403: "请求来源无效。",
                404: "未找到该资源。", 413: "提交内容过长。", 429: "请求频繁，请稍后再试。",
                503: "当前仅提供教学演示，尚未挂载模型和材料库。"}
    return jsonify(error=messages.get(exc.code, "请求未完成。")), exc.code


@app.post("/api/auth/<action>")
def sign_in(action):
    handlers = {"register": access.register, "login": access.login, "activate": access.activate}
    if action not in handlers:
        abort(404)
    token = handlers[action](request.get_json())
    response = jsonify(ok=True)
    response.set_cookie(access.COOKIE, token, max_age=access.SESSION_SECONDS, httponly=True,
                        secure=g.origin.startswith("https://"), samesite="Lax")
    return response


@app.post("/api/auth/logout")
def sign_out():
    access.logout(request.cookies[access.COOKIE])
    response = jsonify(ok=True)
    response.delete_cookie(access.COOKIE, secure=g.origin.startswith("https://"), httponly=True, samesite="Lax")
    return response


@app.get("/api/tutorial")
def tutorial_data():
    return jsonify(tutorial.example())


@app.get("/api/summary")
def summary():
    stats = {}
    data = {}
    if READY:
        with index_lock:
            db = index()
            stats = dict(db.execute("SELECT count(*) AS total, count(mp_id) AS matched FROM entries").fetchone())
            stats.update(db.execute("SELECT * FROM release").fetchone())
        data = read(REGISTRY)
    user = None
    if g.user:
        user = dict(name=g.user["name"], admin=bool(g.user["admin"]), quota=access.quota(g.user["id"]))
    remote = cmsg.available_to(g.user)
    local = advisor.available()
    return jsonify(user=user, configured=READY, registry=data.get("summary", {}), database=stats,
                   projects=project_files() if user else {}, max_candidates=planner.MAX_CANDIDATES,
                   assistant=dict(default_provider="cmsg" if remote else "local",
                                  model=cmsg.MODEL if remote else advisor.ENGINE, available=remote or local,
                                  local=dict(available=local, model=advisor.ENGINE),
                                  cmsg=dict(configured=remote, model=cmsg.MODEL),
                                  max_rounds=autopilot.MAX_ROUNDS, max_calls=autopilot.MAX_CALLS),
                   defaults=prescreen.DEFAULTS, aliases=models.screen_catalog(data) if user and READY else {})


@app.get("/api/models")
def registry():
    data = read(REGISTRY)
    rows = {}
    for key, item in data["models"].items():
        rows[key] = {k: item.get(k) for k in ("name", "version", "elements")}
        rows[key]["acquisition"] = {k: item.get("acquisition", {}).get(k) for k in ("method", "reference")}
    weights = {}
    for key, w in data["weights"].items():
        entry = {k: w.get(k) for k in ("name", "model", "label", "domain", "input_format", "output_format",
                                       "outputs", "files", "version")}
        r = w.get("resources") or {}
        entry.update(device=r.get("device"), rss=r.get("peak_rss_mib"), seconds=(r.get("timing") or {}).get("mean_seconds"),
                     timing=(r.get("timing") or {}).get("scope"), test=(w.get("tests") or {}).get("status"),
                     url=(w.get("acquisition") or {}).get("url"))
        weights[key] = entry
    return jsonify(models=rows, weights=weights, properties=data["properties"])


@app.get("/api/materials")
def search():
    args = request.args
    query = args.get("q", "").strip()[:64]
    filters, binds = [], []
    if re.fullmatch(r"mp-\d+|MPB\d{6}", query, re.I):
        filters.append("mp_id=?" if "-" in query else "id=?")
        binds.append(query.lower() if "-" in query else query.upper())
    elif query:
        filters.append("(instr(formula,?) OR instr(mp_formula,?) OR instr(id,?) OR instr(mp_id,?))")
        binds.extend([query, query, query.upper(), query.lower()])
    if args.get("system"):
        filters.append("crystal_system=?")
        binds.append(args["system"])
    for key, cond in (("gap", "mp_band_gap_ev>=?"), ("hull", "mp_hull_ev_atom<=?")):
        if args.get(key):
            v = float(args[key])
            if not prescreen.number(v) or v < 0:
                raise ValueError("筛选值需为有限非负数")
            filters.append(cond)
            binds.append(v / 1000 if key == "hull" else v)
    if args.get("linked") == "1":
        filters.append("mp_id IS NOT NULL")
    where = " WHERE " + " AND ".join(filters) if filters else ""
    with index_lock:
        db = index()
        total = db.execute("SELECT COUNT(*) FROM entries" + where, binds).fetchone()[0]
        page = max(1, min((total + 19) // 20, int(args.get("page", "1"))))
        rows = db.execute("SELECT * FROM entries" + where + " ORDER BY id LIMIT 20 OFFSET ?",
                          binds + [(page - 1) * 20]).fetchall()
    return jsonify(total=total, page=page, rows=[dict(r) for r in rows])


@app.get("/api/materials/<key>")
def material(key):
    with closing(public_db()) as db:
        row = db.execute("""SELECT id,formula,mp_formula,mp_id,match_status,crystal_system,sg_symbol,
            sg_number,natoms,volume_a3,density_g_cm3,sha,mp_band_gap_ev,mp_gap_method,mp_formation_ev_atom,
            mp_hull_ev_atom,mp_bulk_vrh_gpa,mp_shear_vrh_gpa,mp_poisson,mp_epsilon_static,mp_refractive_index,
            mp_e_max_c_m2,mp_debye_k,mp_ordering,mb_formation_ev_atom,mb_pbe_gap_ev,mb_bulk_vrh_gpa,
            mb_shear_vrh_gpa,mb_refractive_index FROM mp_screening WHERE id=?""", (key,)).fetchone()
        if not row:
            abort(404)
        if request.args.get("format") == "cif":
            if not g.user:
                abort(401)
            throttle(("cif", g.user["id"]), 15)
            return Response(materials.export_cif(db, row["sha"]), mimetype="chemical/x-cif",
                            headers={"Content-Disposition": f'attachment; filename="{row["id"]}.cif"'})
        return jsonify(dict(row))


@app.get("/api/projects/<project>")
def document(project):
    entry = project_files().get(project)
    file_id = request.args.get("file")
    if not entry or not any(x["id"] == file_id for x in entry["files"]):
        abort(404)
    if entry.get("archived"):
        source = archive_sync.document(project, file_id)
        if source is None:
            abort(404)
        return jsonify(html=render_markdown(source))
    return jsonify(html=render_report(project_root() / project / file_id))


@app.get("/api/projects")
def projects():
    return jsonify(project_files())


@app.get("/api/projects/<project>/download/<kind>")
def download_project(project, kind):
    entry = project_files().get(project)
    if not entry or kind not in ("report", "bundle"):
        abort(404)
    if entry.get("archived"):
        if kind == "bundle":
            return send_file(BytesIO(archive_sync.bundle(project)), as_attachment=True,
                             download_name=project + "_入围结构.zip", mimetype="application/zip")
        report = archive_sync.document(project, archive_sync.REPORT)
        return send_file(BytesIO(project_runs.portable_report(report).encode()), as_attachment=True,
                         download_name=project + "_" + archive_sync.REPORT)
    folder = project_root() / project
    file = {"report": folder / "统一筛选报告.md", "bundle": bundle_for(folder)}.get(kind)
    if not file or not file.is_file() or not file.resolve().is_relative_to(folder.resolve()):
        abort(404)
    if kind == "report":
        content = project_runs.portable_report(file.read_text(encoding="utf-8"))
        return send_file(BytesIO(content.encode()), as_attachment=True, download_name=project + "_" + file.name)
    return send_file(file, as_attachment=True, download_name=project + "_" + file.name)


project_runs.register(app, project_root, public_db, render_report)


def main():
    from waitress import serve
    os.umask(0o077)
    access.initialize()
    with (access.STATE / "server.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        access.recover()
        tutorial.example()
        serve(app, host="127.0.0.1", port=PORT, threads=6, max_request_body_size=96000,
              expose_tracebacks=False, ident="CrystalFlow")


if __name__ == "__main__":
    main()
