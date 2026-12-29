"""Local invite administration, expiring server-side sessions and job accounting."""
import argparse
from contextlib import closing, contextmanager
import hashlib
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time

from werkzeug.security import check_password_hash, generate_password_hash

STATE = Path(os.getenv("CRYSTALFLOW_STATE", Path.home() / ".local/share/crystalflow")).resolve()
SESSION_SECONDS = 7 * 86400
MAX_PROJECTS = int(os.getenv("CRYSTALFLOW_PROJECTS", "8"))
DAILY = int(os.getenv("CRYSTALFLOW_DAILY", "4"))
MAX_QUEUE = int(os.getenv("CRYSTALFLOW_QUEUE", "8"))
COOKIE = "crystalflow_session"


@contextmanager
def transaction():
    with closing(sqlite3.connect(STATE / "access.sqlite3", timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        yield db


def initialize():
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with transaction() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS users(
                id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password TEXT NOT NULL, enabled INTEGER DEFAULT 1, created INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS invitations(
                id INTEGER PRIMARY KEY, digest TEXT UNIQUE NOT NULL, expires INTEGER NOT NULL,
                claimed INTEGER REFERENCES users, revoked INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS sessions(
                digest TEXT PRIMARY KEY, owner INTEGER NOT NULL REFERENCES users, expires INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS jobs(
                id INTEGER PRIMARY KEY, owner INTEGER NOT NULL REFERENCES users, project TEXT,
                created INTEGER NOT NULL, status TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS daily_jobs ON jobs(owner, created);
            CREATE UNIQUE INDEX IF NOT EXISTS one_active ON jobs(owner)
                WHERE status IN ('queued','running');
            CREATE TABLE IF NOT EXISTS administrators(
                owner INTEGER PRIMARY KEY REFERENCES users, activation TEXT UNIQUE);
            CREATE TABLE IF NOT EXISTS quotas(
                owner INTEGER PRIMARY KEY REFERENCES users, daily INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS archives(
                project TEXT PRIMARY KEY, digest TEXT NOT NULL, metadata TEXT NOT NULL,
                documents TEXT NOT NULL, bundle BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS archive_status(
                id INTEGER PRIMARY KEY CHECK(id=1), checked INTEGER NOT NULL);
        """)


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def issue(hours):
    if not 1 <= hours <= 720:
        raise ValueError("有效期为 1 到 720 小时。")
    token = secrets.token_urlsafe(24)
    with transaction() as db:
        entry = db.execute("INSERT INTO invitations(digest, expires) VALUES (?,?)",
                           (digest(token), int(time.time()) + hours * 3600))
        return entry.lastrowid, token


def validate_name(name):
    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{3,32}", name):
        raise ValueError("账号需为 3–32 个字母、数字、下划线或短横线。")


def credentials(data):
    name, password = data.get("name"), data.get("password")
    validate_name(name)
    if not isinstance(password, str) or not 12 <= len(password) <= 128:
        raise ValueError("密码长度需为 12–128 个字符。")
    return name, password


def bootstrap_admin(name, output):
    """Reserve a new administrator locally. An existing ordinary account is never promoted."""
    validate_name(name)
    code = secrets.token_urlsafe(32)
    with transaction() as db:
        row = db.execute("""SELECT u.id, a.activation FROM users u
                            LEFT JOIN administrators a ON a.owner=u.id WHERE u.name=?""", (name,)).fetchone()
        if row and not row["activation"]:
            raise ValueError("账号已存在，无法签发管理员激活码。")
        if row:
            owner = row["id"]
        else:
            owner = db.execute("INSERT INTO users(name,password,created) VALUES (?,'',?)",
                               (name, int(time.time()))).lastrowid
        db.execute("INSERT OR REPLACE INTO administrators(owner,activation) VALUES (?,?)",
                   (owner, digest(code)))
        port = int(os.getenv("CRYSTALFLOW_PORT", "8766"))
        with open(output, "x", encoding="utf-8", opener=lambda path, flags: os.open(path, flags, 0o600)) as file:
            file.write(f"CrystalFlow 管理员首次登录\nhttp://127.0.0.1:{port}/admin#activate\n\n"
                       f"账号  {name}\n一次性激活码  {code}\n\n"
                       "选择「首次激活」，填入账号、激活码并设置自己的密码。激活成功后可删除本文件。\n")


def activate(data):
    name, password = credentials(data)
    code = data.get("code")
    if not isinstance(code, str) or not code.strip() or password == code.strip():
        raise ValueError("请输入一次性激活码，并另设登录密码。")
    verifier = generate_password_hash(password, method="scrypt")
    with transaction() as db:
        row = db.execute("""SELECT u.id FROM users u JOIN administrators a ON a.owner=u.id
                            WHERE u.name=? AND a.activation=? AND u.enabled=1""",
                         (name, digest(code.strip()))).fetchone()
        if not row:
            raise ValueError("管理员账号或激活码有误，或已完成激活。")
        owner = row["id"]
        db.execute("UPDATE users SET password=? WHERE id=?", (verifier, owner))
        db.execute("UPDATE administrators SET activation=NULL WHERE owner=?", (owner,))
        db.execute("DELETE FROM sessions WHERE owner=?", (owner,))
        return new_session(db, owner)


def register(data):
    name, password = credentials(data)
    code = data.get("code")
    if not isinstance(code, str) or not code.strip():
        raise ValueError("请输入一次性邀请码。")
    verifier = generate_password_hash(password, method="scrypt")
    with transaction() as db:
        now = int(time.time())
        row = db.execute("""SELECT id FROM invitations WHERE digest=? AND expires>?
                            AND claimed IS NULL AND revoked=0""", (digest(code.strip()), now)).fetchone()
        if not row:
            raise ValueError("邀请码无效、已使用或已过期。")
        try:
            owner = db.execute("INSERT INTO users(name,password,created) VALUES (?,?,?)",
                               (name, verifier, now)).lastrowid
        except sqlite3.IntegrityError as exc:
            raise ValueError("账号已存在，请更换名称或登录。") from exc
        db.execute("UPDATE invitations SET claimed=? WHERE id=?", (owner, row["id"]))
        return new_session(db, owner)


def new_session(db, owner):
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
    db.execute("INSERT INTO sessions VALUES (?,?,?)", (digest(token), owner, now + SESSION_SECONDS))
    return token


def login(data):
    name, password = credentials(data)
    with transaction() as db:
        row = db.execute("SELECT * FROM users WHERE name=? AND enabled=1", (name,)).fetchone()
    if not row or not row["password"] or not check_password_hash(row["password"], password):
        raise ValueError("账号或密码有误，或计算权限已撤销。")
    with transaction() as db:
        return new_session(db, row["id"])


def account(token):
    if not token:
        return None
    with transaction() as db:
        user = db.execute("""SELECT u.id, u.name, a.owner IS NOT NULL AS admin
                         FROM sessions s JOIN users u ON u.id=s.owner
                         LEFT JOIN administrators a ON a.owner=u.id AND a.activation IS NULL
                         WHERE s.digest=? AND s.expires>? AND u.enabled=1""",
                         (digest(token), int(time.time()))).fetchone()
        return dict(user) if user else None


def logout(token):
    with transaction() as db:
        db.execute("DELETE FROM sessions WHERE digest=?", (digest(token),))


def workspace(owner):
    folder = STATE / "accounts" / str(int(owner))
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    return folder


def used(db, owner):
    return db.execute("SELECT COUNT(*) FROM jobs WHERE owner=? AND created>? AND status!='cancelled'",
                      (owner, int(time.time()) - 86400)).fetchone()[0]


def daily_limit(db, owner):
    row = db.execute("SELECT daily FROM quotas WHERE owner=?", (owner,)).fetchone()
    return row["daily"] if row else DAILY


def quota(owner):
    with transaction() as db:
        limit = daily_limit(db, owner)
        return dict(daily=limit, remaining=max(0, limit - used(db, owner)), projects=MAX_PROJECTS)


def admit(owner, project):
    with transaction() as db:
        if not db.execute("SELECT 1 FROM users WHERE id=? AND enabled=1", (owner,)).fetchone():
            raise ValueError("计算权限已撤销。")
        limit = daily_limit(db, owner)
        if used(db, owner) >= limit:
            raise ValueError(f"已达 24 小时内 {limit} 次计算额度。")
        if db.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0] >= MAX_QUEUE:
            raise ValueError("计算队列已满，请稍后重试。")
        try:
            return db.execute("INSERT INTO jobs(owner,project,created,status) VALUES (?,?,?,'queued')",
                              (owner, project, int(time.time()))).lastrowid
        except sqlite3.IntegrityError as exc:
            raise ValueError("账号已有运行或排队任务，请等待完成。") from exc


def enabled(owner):
    with transaction() as db:
        return bool(db.execute("SELECT 1 FROM users WHERE id=? AND enabled=1", (owner,)).fetchone())


def job_status(job, status):
    with transaction() as db:
        db.execute("UPDATE jobs SET status=? WHERE id=?", (status, job))


def recover():
    with transaction() as db:
        db.execute("UPDATE jobs SET status='interrupted' WHERE status='running'")
        db.execute("UPDATE jobs SET status='cancelled' WHERE status='queued'")


def main():
    parser = argparse.ArgumentParser(description="CrystalFlow 服务器管理员工具")
    commands = parser.add_subparsers(dest="command", required=True)
    issue_parser = commands.add_parser("invite", help="签发单次邀请码")
    issue_parser.add_argument("--hours", type=int, default=72)
    commands.add_parser("list", help="查看账号与待用邀请")
    admin = commands.add_parser("bootstrap-admin", help="创建管理员，或为待激活账号重新签发激活码")
    admin.add_argument("--name", default="admin")
    admin.add_argument("--output", type=Path, required=True, help="仅限本机用户读取的新文件")
    commands.add_parser("sync-projects", help="同步服务器指定的已完成项目")
    commands.add_parser("revoke", help="撤销待用邀请").add_argument("id", type=int)
    commands.add_parser("disable", help="停用账号并注销所有会话").add_argument("name")
    commands.add_parser("enable", help="恢复已停用的账号").add_argument("name")
    args = parser.parse_args()
    initialize()
    if args.command == "bootstrap-admin":
        try:
            bootstrap_admin(args.name, args.output)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        print(f"管理员 {args.name} 待激活。首次登录说明已写入 {args.output}")
        return
    if args.command == "sync-projects":
        import archive_sync
        try:
            print(archive_sync.synchronize())
        except ValueError as exc:
            parser.error(str(exc))
        return
    if args.command == "invite":
        number, code = issue(args.hours)
        print(f"邀请 #{number} · {args.hours} 小时内有效 · 仅显示一次")
        print(code)
        return
    with transaction() as db:
        if args.command == "list":
            for row in db.execute("SELECT id,name,enabled FROM users ORDER BY id"):
                print(row["id"], row["name"], "可用" if row["enabled"] else "已停用")
            for row in db.execute("""SELECT id, datetime(expires,'unixepoch','localtime') FROM invitations
                                     WHERE revoked=0 AND claimed IS NULL AND expires>unixepoch()"""):
                print(f"邀请 #{row[0]} 到期 {row[1]}")
            return
        if args.command == "revoke":
            changed = db.execute("UPDATE invitations SET revoked=1 WHERE id=? AND claimed IS NULL", (args.id,))
        else:
            changed = db.execute("UPDATE users SET enabled=? WHERE name=?", (int(args.command == "enable"), args.name))
            if args.command == "disable":
                db.execute("DELETE FROM sessions WHERE owner=(SELECT id FROM users WHERE name=?)", (args.name,))
        if not changed.rowcount:
            parser.error("账号或待用邀请不存在。")


if __name__ == "__main__":
    os.umask(0o077)
    main()
