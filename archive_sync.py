"""Import a batch of completed screening projects into the private project library."""
from datetime import datetime
import fcntl
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import time
from zipfile import BadZipFile, ZipFile
import zlib

import access

REPORT = "统一筛选报告.md"
HEADINGS = ["1 筛选背景", "2 目标和应用场景", "3 筛选总材料池", "4 筛选流程", "5 筛选结果", "6 补充说明"]
BUNDLE_LINK = re.compile(r"\]\((rounds/r[0-9]+/(?:revision/)?(?:screen|phase)/入围结构\.zip)\)")
METRICS = ("正对照召回率", "负对照入围率", "候选池压缩率")


def sources():
    raw = os.environ.get("CRYSTALFLOW_SYNC_PROJECTS", "")
    names = [name.strip() for name in raw.split(",") if name.strip()]
    if len(names) != len(set(names)) or any(not re.fullmatch(r"work[1-9][0-9]*", name) for name in names):
        raise ValueError("请核对服务器的项目清单，项目编号应为互不重复的 workN。")
    return names


def library(db):
    projects = {row["project"]: json.loads(row["metadata"])
                for row in db.execute("SELECT project,metadata FROM archives")}
    return dict(sorted(projects.items(), key=lambda item: item[1]["number"]))


def overview():
    with access.transaction() as db:
        last = db.execute("SELECT checked FROM archive_status WHERE id=1").fetchone()
        return dict(projects=library(db), checked=last["checked"] if last else None,
                    configured=bool(os.getenv("CRYSTALFLOW_PROJECT_ROOT")), sources=sources())


def document(project, file_id):
    with access.transaction() as db:
        row = db.execute("SELECT documents FROM archives WHERE project=?", (project,)).fetchone()
        return json.loads(row[0]).get(file_id) if row else None


def bundle(project):
    with access.transaction() as db:
        row = db.execute("SELECT bundle FROM archives WHERE project=?", (project,)).fetchone()
        return row[0] if row else None


def validate_bundle(content):
    with ZipFile(BytesIO(content)) as package:
        entries = package.infolist()
        names = set(package.namelist())
        if len(names) != len(entries) or "queue.json" not in names:
            raise ValueError("结构包缺少入围清单或含重复文件。")
        if sum(item.file_size for item in entries) > 256 * 1024 * 1024:
            raise ValueError("结构包解压后超过 256 MiB。")
        for item in entries:
            if not re.fullmatch(r"(?:inputs|candidates)/[\w.-]+\.cif|(?:pilot/)?[\w.-]+\.json|report\.md", item.filename):
                raise ValueError("结构包包含不支持的文件。")
            if item.flag_bits & 1 or (item.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError("结构包包含加密文件或符号链接。")
        queue = json.loads(package.read("queue.json"))
        if not isinstance(queue, list) or not queue or not all(isinstance(row, dict) for row in queue):
            raise ValueError("入围清单为空或格式有误。")
        cifs = {Path(name).stem: name for name in names if name.endswith(".cif")}
        if (len(cifs) != len(queue) or len(cifs) != sum(n.endswith(".cif") for n in names)
                or set(cifs) != {row.get("id") for row in queue}):
            raise ValueError("入围编号与 CIF 文件不一致。")
        for row in queue:
            name = cifs[row["id"]]
            if row.get("cif") != name:
                raise ValueError("入围清单中的结构路径不一致。")
            data = package.read(name)
            checksum = hashlib.sha256(data).hexdigest()
            if not data or row.get("sha256") != checksum or row.get("cif_sha256", checksum) != checksum:
                raise ValueError("CIF 文件为空或校验值不一致。")
        if "report.md" in names:
            package.read("report.md").decode("utf-8")
        for name in names:
            if name.endswith(".json") and name != "queue.json":
                json.loads(package.read(name))
        return len(cifs)


def final_metrics(report):
    values = {}
    for line in report.splitlines():
        columns = [cell.strip() for cell in line.strip("|").split("|")]
        if len(columns) == 5 and columns[0] in METRICS:
            match = re.search(r"(\d+(?:\.\d+)?)\s*%", columns[3])
            if match:
                values[columns[0]] = match[1] + "%"
    return [values.get(key) for key in METRICS]


def snapshot(root, name):
    folder = root / name
    if folder.is_symlink() or not folder.is_dir() or (folder / "rounds").is_symlink():
        raise ValueError("项目目录缺失或为符号链接。")
    stamps = {}
    checksum = hashlib.sha256()

    def read_file(path, max_mib):
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"缺少 {path.name} 或文件为符号链接。")
        info = path.stat()
        if not 0 < info.st_size <= max_mib * 1024 * 1024:
            raise ValueError(f"{path.name} 为空或超出 {max_mib} MiB。")
        data = path.read_bytes()
        stamps[path] = info
        checksum.update(str(path.relative_to(folder)).encode() + b"\0")
        checksum.update(hashlib.sha256(data).digest())
        return data

    rounds = sorted((p for p in (folder / "rounds").glob("r*") if re.fullmatch(r"r[0-9]+", p.name)),
                    key=lambda p: int(p.name[1:]), reverse=True)
    if not rounds:
        raise ValueError("缺少轮次记录。")
    documents, files = {}, []
    paths = [folder / REPORT, folder / "project.md", *(p / "round.md" for p in rounds)]
    for path in paths:
        file_id = str(path.relative_to(folder))
        documents[file_id] = read_file(path, 4).decode("utf-8-sig")
        if not documents[file_id].strip():
            raise ValueError(f"{path.name} 缺少正文。")
        label = {"project": "项目任务书", "round": path.parent.name + " 轮次记录"}.get(path.stem, path.stem)
        files.append(dict(id=file_id, name=label, date=datetime.fromtimestamp(stamps[path].st_mtime).date().isoformat()))

    report = documents[REPORT]
    if re.findall(r"^## (.+)$", report.replace("\r\n", "\n"), re.M) != HEADINGS:
        raise ValueError("统一筛选报告的六个章节不齐。")
    title = re.search(r"^#\s+(.+)$", report, re.M)
    links = set(BUNDLE_LINK.findall(report))
    if not title or len(links) != 1:
        raise ValueError("请核对统一报告标题和最终入围结构包链接。")
    relative = links.pop()
    if Path(relative).parts[1] not in {p.name for p in rounds}:
        raise ValueError("结构包对应的轮次缺少记录。")
    package = read_file(folder / relative, 64)
    count = validate_bundle(package)
    heading = re.sub(r"^项目\s*\d+\s*", "", title[1].strip()).removesuffix("筛选报告")
    meta = dict(title=heading or title[1], number=int(name[4:]), source=name, archived=True,
                rounds=len(rounds), files=files, bundle=True, structures=count, metrics=final_metrics(report),
                updated=datetime.fromtimestamp(max(s.st_mtime for s in stamps.values())).date().isoformat())
    return (checksum.hexdigest(), json.dumps(meta, ensure_ascii=False),
            json.dumps(documents, ensure_ascii=False), package), stamps


def synchronize():
    """Validate every source before publishing. The lock also serializes CLI and web imports."""
    root = os.getenv("CRYSTALFLOW_PROJECT_ROOT")
    names = sources()
    if not root or not names:
        raise ValueError("请先在服务器设置项目根目录与同步清单。")
    with (access.STATE / "archive.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("已有同步任务正在运行，请稍后刷新。") from exc
        batch, stamps = {}, {}
        for name in names:
            try:
                batch["archive-" + name], info = snapshot(Path(root).resolve(), name)
                stamps.update(info)
            except (OSError, BadZipFile, UnicodeError, json.JSONDecodeError, TypeError,
                    RuntimeError, zlib.error, EOFError) as exc:
                raise ValueError(f"{name} 的报告、清单或结构包无法读取，本批次未写入。") from exc
            except ValueError as exc:
                raise ValueError(f"{name} 同步失败。{exc} 本批次未写入。") from exc
        for path, before in stamps.items():
            try:
                after = path.stat()
            except OSError as exc:
                raise ValueError("源文件已移除，请核对后重新同步。") from exc
            if before.st_mtime_ns != after.st_mtime_ns or not os.path.samestat(before, after):
                raise ValueError("同步期间有文件更新，请重新同步。")
        added = updated = 0
        with access.transaction() as db:
            old = dict(db.execute("SELECT project,digest FROM archives"))
            for key, row in batch.items():
                if old.get(key) == row[0]:
                    continue
                if key in old:
                    updated += 1
                else:
                    added += 1
                db.execute("""INSERT OR REPLACE INTO archives(project,digest,metadata,documents,bundle)
                              VALUES (?,?,?,?,?)""", (key, *row))
            db.execute("INSERT OR REPLACE INTO archive_status(id,checked) VALUES (1,?)", (int(time.time()),))
        return dict(added=added, updated=updated, unchanged=len(batch) - added - updated)
