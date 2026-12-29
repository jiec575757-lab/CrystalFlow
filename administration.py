"""Administrator-only endpoints for project snapshots and site operations."""
import subprocess
import time

from flask import Blueprint, g, jsonify, request
import psutil

import access
import archive_sync

management = Blueprint("management", __name__, url_prefix="/api/admin")


@management.before_request
def require_admin():
    if not g.user["admin"]:
        return jsonify(error="此操作需要管理员账号。"), 403


@management.get("/projects")
def projects():
    return jsonify(archive_sync.overview())


@management.post("/sync")
def sync():
    if request.get_json():
        raise ValueError("同步清单由服务器指定。")
    result = archive_sync.synchronize()
    return jsonify(**archive_sync.overview(), result=result)


@management.get("/accounts")
def accounts():
    now = int(time.time())
    with access.transaction() as db:
        users = db.execute("""SELECT u.id, u.name, u.enabled, a.owner IS NOT NULL AS admin,
                             COALESCE(q.daily, ?) AS daily, COUNT(j.id) AS used
                             FROM users u LEFT JOIN administrators a ON a.owner=u.id
                             LEFT JOIN quotas q ON q.owner=u.id
                             LEFT JOIN jobs j ON j.owner=u.id AND j.created>? AND j.status!='cancelled'
                             GROUP BY u.id ORDER BY admin DESC, u.id""", (access.DAILY, now - 86400)).fetchall()
        invites = db.execute("""SELECT id, expires FROM invitations WHERE claimed IS NULL
                                AND revoked=0 AND expires>? ORDER BY id DESC""", (now,)).fetchall()
    return jsonify(users=[dict(row) for row in users], invitations=[dict(row) for row in invites])


@management.post("/accounts/<int:owner>")
def update_account(owner):
    data = request.get_json()
    with access.transaction() as db:
        if not db.execute("""SELECT 1 FROM users WHERE id=? AND id NOT IN
                             (SELECT owner FROM administrators)""", (owner,)).fetchone():
            raise ValueError("请选择普通计算账号。")
        if set(data) == {"enabled"} and type(data["enabled"]) is bool:
            db.execute("UPDATE users SET enabled=? WHERE id=?", (data["enabled"], owner))
            if not data["enabled"]:
                db.execute("DELETE FROM sessions WHERE owner=?", (owner,))
        elif set(data) == {"daily"} and type(data["daily"]) is int and 0 <= data["daily"] <= 1000:
            db.execute("INSERT OR REPLACE INTO quotas(owner,daily) VALUES (?,?)", (owner, data["daily"]))
        else:
            raise ValueError("请选择账号状态，或填写 0–1000 的整数作为每日额度。")
    return jsonify(ok=True)


@management.post("/invitations")
def invite():
    hours = request.get_json().get("hours")
    if type(hours) is not int:
        raise ValueError("请输入整数小时。")
    number, code = access.issue(hours)
    with access.transaction() as db:
        expires = db.execute("SELECT expires FROM invitations WHERE id=?", (number,)).fetchone()[0]
    return jsonify(id=number, code=code, expires=expires)


@management.post("/invitations/<int:number>/revoke")
def revoke(number):
    with access.transaction() as db:
        changed = db.execute("""UPDATE invitations SET revoked=1 WHERE id=? AND claimed IS NULL
                                AND revoked=0 AND expires>?""", (number, int(time.time())))
        if not changed.rowcount:
            raise ValueError("该邀请已失效或已被使用。")
    return jsonify(ok=True)


def gpu_usage():
    try:
        result = subprocess.run(["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total",
                                 "--format=csv,noheader,nounits"], timeout=2, check=True,
                                capture_output=True, text=True)
        devices = []
        for line in result.stdout.splitlines():
            name, load, used, total = line.rsplit(",", 3)
            devices.append(dict(name=name, load=int(load), used=int(used), total=int(total)))
        return devices
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


@management.get("/resources")
def resources():
    with access.transaction() as db:
        rows = db.execute("""SELECT j.id, u.name, j.project, j.created, j.status FROM jobs j
                             JOIN users u ON u.id=j.owner WHERE j.status IN ('queued','running')
                             ORDER BY j.id""").fetchall()
    memory = psutil.virtual_memory()
    return jsonify(jobs=[dict(row) for row in rows], capacity=access.MAX_QUEUE,
                   cpu=psutil.cpu_percent(interval=0.1), cores=psutil.cpu_count(),
                   ram=dict(used=memory.total - memory.available, total=memory.total),
                   devices=gpu_usage(), checked=int(time.time()))
